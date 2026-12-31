from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path

# Geçmiş sonuç CSV'lerinin durduğu klasör
RESULTS_DIR = Path("tjk_results")
OUTPUT_JSON = Path("fg_tjk_priors.json")

# Bayesian shrinkage güven ağırlıkları
K_JOCKEY_SURFACE = 40.0
K_TRAINER = 40.0
K_DAM_SURFACE = 25.0

# Zaman aşımı (Time Decay) yarı ömürleri (gün)
HALF_LIFE_JOCKEY_TRAINER = 180.0  # Jokey ve antrenör formu için 6 ay
HALF_LIFE_DAM = 730.0             # Anne hattı için 2 yıl

# Antrenör sözlüğünden temizlenecek jenerik/gürültülü kayıtlar
NOISE_TRAINERS = {
    "AT SAHIBI",
    "AT SAHIBI VEKILI",
    "SAHIBI",
    "VEKILI",
    "BOS",
    "YOK",
    "",
}

# Türkçe -> ASCII dönüşüm tablosu (İ/ı/Ş/Ğ/Ü/Ö/Ç uyuşmazlıklarını önler)
TR_TRANS = str.maketrans({
    "İ": "I", "I": "I", "ı": "I", "i": "I",
    "Ş": "S", "ş": "S",
    "Ğ": "G", "ğ": "G",
    "Ü": "U", "ü": "U",
    "Ö": "O", "ö": "O",
    "Ç": "C", "ç": "C",
})


def norm_key(text: str) -> str:
    """Türkçe karakterleri ASCII'ye çevirip boşlukları temizleyerek standart anahtar üretir."""
    if not text:
        return ""
    s = text.translate(TR_TRANS).upper().strip()
    s = re.sub(r"\bAP\b", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def is_valid_trainer(name: str) -> bool:
    return name not in NOISE_TRAINERS and len(name) > 2


def detect_surface(header_line: str) -> str:
    u = header_line.translate(TR_TRANS).upper()
    if "SENTETIK" in u:
        return "S"
    if "CIM" in u or "TURF" in u:
        return "Ç"
    return "K"


def parse_agf_percent(raw_agf: str) -> float | None:
    if not raw_agf:
        return None
    m = re.search(r"%(\d+(?:[.,]\d+)?)", raw_agf)
    return float(m.group(1).replace(",", ".")) if m else None


def parse_odds(raw_odds: str) -> float | None:
    if not raw_odds:
        return None
    m = re.search(r"(\d+(?:[.,]\d+)?)", raw_odds)
    return float(m.group(1).replace(",", ".")) if m else None


def get_field_bucket(n: int) -> str:
    if n <= 7:
        return "small_<=7"
    if n <= 11:
        return "medium_8_11"
    if n <= 14:
        return "large_12_14"
    return "huge_15+"


def extract_city_from_filename(filename: str) -> str:
    # Örn: "30.12.2026-Şanlıurfa-GunlukYarisSonuclari-TR.csv" -> "SANLIURFA"
    parts = filename.split("-")
    raw = parts[1].strip() if len(parts) >= 2 else "GENEL"
    return norm_key(raw)


def extract_date_from_filename(filename: str) -> datetime | None:
    # Örn: "30.12.2026-Şanlıurfa-GunlukYarisSonuclari-TR.csv"
    m = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})", filename)
    if m:
        try:
            return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    return None


def decay_weight(race_date: datetime | None, ref_date: datetime, half_life: float) -> float:
    if race_date is None:
        return 1.0
    delta_days = max(0, (ref_date - race_date).days)
    return 2.0 ** (-delta_days / half_life)


def record_race_calibration(city: str, runners: list[dict], cal_stats: dict):
    """
    runners: [{'rank': int, 'agf': float|None, 'odds': float|None}, ...]
    Her yarış bittiğinde 1 kez çağrılır.
    """
    if not runners:
        return

    agf_runners = [r for r in runners if r.get("agf") and r["agf"] > 0]
    if not agf_runners:
        return

    winner = next((r for r in runners if r.get("rank") == 1), None)
    if not winner:
        return

    fav = max(agf_runners, key=lambda r: r["agf"])
    fav_won = 1 if fav is winner else 0
    bucket = get_field_bucket(len(runners))

    cal_stats["global_races"] += 1
    cal_stats["global_fav_wins"] += fav_won

    c = cal_stats["city_stats"][city]
    c["races"] += 1
    c["fav_wins"] += fav_won
    if winner.get("odds") and winner["odds"] > 1.0:
        c["winner_odds_sum"] += winner["odds"]

    f = cal_stats["field_stats"][bucket]
    f["races"] += 1
    f["fav_wins"] += fav_won


def parse_result_csv(path: Path, stats: dict, cal_stats: dict, ref_date: datetime):
    """Tek bir TJK sonuç CSV dosyasını okuyup sayaçları ve kalibrasyon verisini günceller."""
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        lines = [line.strip() for line in f if line.strip()]

    city = extract_city_from_filename(path.name)
    race_date = extract_date_from_filename(path.name)
    w_jt = decay_weight(race_date, ref_date, HALF_LIFE_JOCKEY_TRAINER)
    w_dam = decay_weight(race_date, ref_date, HALF_LIFE_DAM)

    current_surface = "K"
    in_race = False
    race_runners: list[dict] = []

    for line in lines:
        cols = [c.strip() for c in line.split(";")]
        upper = line.translate(TR_TRANS).upper()

        if re.match(r"^\d+\.\s*KOSU", upper):
            if race_runners:
                record_race_calibration(city, race_runners, cal_stats)
                race_runners = []
            current_surface = detect_surface(line)
            in_race = True
            continue

        if not in_race:
            continue

        if len(cols) >= 10 and re.match(r"^\d+$", cols[0]):
            if "(KOSMAZ)" in upper:
                continue

            rank = int(cols[0])
            is_win = 1 if rank == 1 else 0

            # Anne=4, Jokey=6, Antrenör=8, AGF=10, Ganyan=13
            dam = norm_key(cols[4]) if len(cols) > 4 else ""
            jockey = norm_key(cols[6]) if len(cols) > 6 else ""
            trainer = norm_key(cols[8]) if len(cols) > 8 else ""
            agf = parse_agf_percent(cols[10]) if len(cols) > 10 else None
            odds = parse_odds(cols[13]) if len(cols) > 13 else None

            race_runners.append({"rank": rank, "agf": agf, "odds": odds})

            stats["total_runs"] += 1
            stats["total_wins"] += is_win
            stats["surface_runs"][current_surface] += 1
            stats["surface_wins"][current_surface] += is_win

            # [weighted_wins, weighted_runs, raw_wins, raw_runs]
            if jockey:
                key = f"{jockey}|{current_surface}"
                s = stats["jockey_surface"][key]
                s[0] += is_win * w_jt
                s[1] += w_jt
                s[2] += is_win
                s[3] += 1

            if trainer and is_valid_trainer(trainer):
                s = stats["trainer"][trainer]
                s[0] += is_win * w_jt
                s[1] += w_jt
                s[2] += is_win
                s[3] += 1

            if dam:
                key = f"{dam}|{current_surface}"
                s = stats["dam_surface"][key]
                s[0] += is_win * w_dam
                s[1] += w_dam
                s[2] += is_win
                s[3] += 1

    if race_runners:
        record_race_calibration(city, race_runners, cal_stats)


def bayesian_rate(w_wins: float, w_runs: float, prior_p: float, k: float) -> float:
    return round((w_wins + k * prior_p) / (w_runs + k), 4)


def finalize_beta_multipliers(cal_stats: dict, min_races: int = 40) -> dict:
    """
    Her şehir ve at sayısı grubu için Türkiye ortalamasına göre
    ölçülü Bayesian beta çarpanı üretir (0.85 - 1.12 bandında).
    """
    global_races = cal_stats["global_races"]
    global_fav_wins = cal_stats["global_fav_wins"]
    global_fav_rate = (global_fav_wins / global_races) if global_races > 0 else 0.30

    city_beta = {}
    city_report = {}
    for city, st in sorted(cal_stats["city_stats"].items()):
        n = st["races"]
        if n < min_races:
            continue
        smoothed_rate = (st["fav_wins"] + 25.0 * global_fav_rate) / (n + 25.0)
        raw_mult = smoothed_rate / max(0.05, global_fav_rate)
        mult = max(0.85, min(1.12, raw_mult ** 0.50))
        city_beta[city] = round(mult, 3)
        city_report[city] = {
            "races": n,
            "fav_win_rate": round(st["fav_wins"] / n, 3),
            "avg_winner_odds": round(st["winner_odds_sum"] / max(1, n), 2),
            "beta_mult": round(mult, 3),
        }

    field_size_beta = {}
    for bucket, st in sorted(cal_stats["field_stats"].items()):
        n = st["races"]
        if n < min_races:
            continue
        smoothed_rate = (st["fav_wins"] + 30.0 * global_fav_rate) / (n + 30.0)
        raw_mult = smoothed_rate / max(0.05, global_fav_rate)
        mult = max(0.82, min(1.15, raw_mult ** 0.45))
        field_size_beta[bucket] = round(mult, 3)

    return {
        "global_fav_win_rate": round(global_fav_rate, 3),
        "city_beta": city_beta,
        "field_size_beta": field_size_beta,
        "city_report": city_report,
    }


def main():
    stats = {
        "total_runs": 0,
        "total_wins": 0,
        "surface_runs": defaultdict(int),
        "surface_wins": defaultdict(int),
        "jockey_surface": defaultdict(lambda: [0.0, 0.0, 0, 0]),
        "trainer": defaultdict(lambda: [0.0, 0.0, 0, 0]),
        "dam_surface": defaultdict(lambda: [0.0, 0.0, 0, 0]),
    }
    cal_stats = {
        "global_races": 0,
        "global_fav_wins": 0,
        "city_stats": defaultdict(lambda: {"races": 0, "fav_wins": 0, "winner_odds_sum": 0.0}),
        "field_stats": defaultdict(lambda: {"races": 0, "fav_wins": 0}),
    }

    if not RESULTS_DIR.exists():
        print(f"Klasör bulunamadı: {RESULTS_DIR}. Önce sonuç CSV'lerini buraya koyun.")
        return

    ref_date = datetime.now()
    files = sorted(RESULTS_DIR.glob("*.csv"))
    for fp in files:
        parse_result_csv(fp, stats, cal_stats, ref_date)

    if stats["total_runs"] == 0:
        print("İşlenecek sonuç satırı bulunamadı.")
        return

    global_p = stats["total_wins"] / stats["total_runs"]
    surface_baselines = {
        surf: round(stats["surface_wins"][surf] / max(1, stats["surface_runs"][surf]), 4)
        for surf in ("K", "S", "Ç")
    }

    output = {
        "meta": {
            "files_processed": len(files),
            "total_runs": stats["total_runs"],
            "global_win_rate": round(global_p, 4),
            "surface_baselines": surface_baselines,
        },
        "jockey_surface": {},
        "trainer": {},
        "dam_surface": {},
    }

    # Format: [decayed_win_rate, raw_runs, raw_wins]
    for key, (ww, wr, rw, rn) in stats["jockey_surface"].items():
        if rn >= 5:
            surf = key.split("|")[-1]
            p0 = surface_baselines.get(surf, global_p)
            output["jockey_surface"][key] = [bayesian_rate(ww, wr, p0, K_JOCKEY_SURFACE), rn, rw]

    for key, (ww, wr, rw, rn) in stats["trainer"].items():
        if rn >= 5:
            output["trainer"][key] = [bayesian_rate(ww, wr, global_p, K_TRAINER), rn, rw]

    for key, (ww, wr, rw, rn) in stats["dam_surface"].items():
        if rn >= 10:  # Overfitting önlemi: en az 10 koşu
            surf = key.split("|")[-1]
            p0 = surface_baselines.get(surf, global_p)
            output["dam_surface"][key] = [bayesian_rate(ww, wr, p0, K_DAM_SURFACE), rn, rw]

    cal = finalize_beta_multipliers(cal_stats)
    output["calibration"] = cal

    # Atomik JSON yazma ve doğrulama
    temp_json = OUTPUT_JSON.with_suffix(".tmp")
    with open(temp_json, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, separators=(",", ":"))

    with open(temp_json, "r", encoding="utf-8") as f:
        json.load(f)

    os.replace(temp_json, OUTPUT_JSON)

    print(
        f"Tamamlandı: {OUTPUT_JSON} ({len(files)} dosya, "
        f"global kazanma oranı: %{global_p * 100:.2f}, "
        f"kalibrasyon yarışı: {cal_stats['global_races']})"
    )


if __name__ == "__main__":
    main()
