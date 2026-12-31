import csv
import json
import os
import re
from collections import defaultdict
from pathlib import Path

# Geçmiş sonuç CSV'lerinin durduğu klasör
RESULTS_DIR = Path("tjk_results")
OUTPUT_JSON = Path("fg_tjk_priors.json")

# Bayesian shrinkage güven ağırlıkları (k ne kadar büyükse, az koşan isim o kadar genel ortalamaya çekilir)
K_JOCKEY_SURFACE = 40.0
K_TRAINER = 40.0
K_DAM_SURFACE = 25.0


def norm_key(text: str) -> str:
    """Türkçe karakterleri ve boşlukları temizleyip standart eşleşme anahtarı üretir."""
    if not text:
        return ""
    s = text.upper().strip()
    s = re.sub(r"\bAP\b", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def detect_surface(header_line: str) -> str:
    u = header_line.upper()
    if "SENTETİK" in u or "SENTETIK" in u:
        return "S"
    if "ÇİM" in u or "CIM" in u or "TURF" in u:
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


def parse_result_csv(path: Path, stats: dict):
    """Tek bir TJK sonuç CSV dosyasını okuyup sayaçları ve kalibrasyon verisini günceller."""
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        lines = [line.strip() for line in f if line.strip()]

    city = extract_city_from_filename(path.name)
    current_surface = "K"
    in_race = False
    race_runners: list[dict] = []

    for line in lines:
        cols = [c.strip() for c in line.split(";")]
        upper = line.upper()

        if re.match(r"^\d+\.\s*(KOSU|KOŞU)", upper):
            # Önceki yarışı kalibrasyona kaydet
            if race_runners:
                record_race_calibration(city, race_runners)
                race_runners = []
            current_surface = detect_surface(line)
            in_race = True
            continue

        if not in_race:
            continue

        if len(cols) >= 10 and re.match(r"^\d+$", cols[0]):
            if "(KOŞMAZ)" in upper or "(KOSMAZ)" in upper:
                continue

            rank = int(cols[0])
            is_win = 1 if rank == 1 else 0

            # Sütun indeksleri: Anne=4, Jokey=6, Antrenör=8, AGF=10, Ganyan=11 (varsa)
            dam = norm_key(cols[4]) if len(cols) > 4 else ""
            jockey = norm_key(cols[6]) if len(cols) > 6 else ""
            trainer = norm_key(cols[8]) if len(cols) > 8 else ""
            agf = parse_agf_percent(cols[10]) if len(cols) > 10 else None
            odds = parse_odds(cols[13]) if len(cols) > 13 else None

            race_runners.append({"rank": rank, "agf": agf, "odds": odds})

            stats["total_runs"] += 1
            stats["total_wins"] += is_win

            if jockey:
                key = f"{jockey}|{current_surface}"
                stats["jockey_surface"][key][0] += is_win
                stats["jockey_surface"][key][1] += 1

            if trainer:
                stats["trainer"][trainer][0] += is_win
                stats["trainer"][trainer][1] += 1

            if dam:
                key = f"{dam}|{current_surface}"
                stats["dam_surface"][key][0] += is_win
                stats["dam_surface"][key][1] += 1

    # Dosyadaki son yarışı da kaydet
    if race_runners:
        record_race_calibration(city, race_runners)
        
def bayesian_rate(wins: int, runs: int, prior_p: float, k: float) -> float:
    return round((wins + k * prior_p) / (runs + k), 4)

def get_field_bucket(n: int) -> str:
    if n <= 7:
        return "small_<=7"
    if n <= 11:
        return "medium_8_11"
    if n <= 14:
        return "large_12_14"
    return "huge_15+"


def extract_city_from_filename(filename: str) -> str:
    # Örn: "30.12.2026-Şanlıurfa-GunlukYarisSonuclari-TR.csv" -> "ŞANLIURFA"
    parts = filename.split("-")
    return parts[1].strip().upper() if len(parts) >= 2 else "GENEL"


# --- Döngü dışında sayaçları tanımla ---
global_races = 0
global_fav_wins = 0
city_stats = defaultdict(lambda: {"races": 0, "fav_wins": 0, "winner_odds_sum": 0.0})
field_stats = defaultdict(lambda: {"races": 0, "fav_wins": 0})


def record_race_calibration(city: str, runners: list[dict]):
    """
    runners: [{'rank': int, 'agf': float|None, 'odds': float|None}, ...]
    Her yarış bittiğinde 1 kez çağrılır.
    """
    global global_races, global_fav_wins
    if not runners:
        return

    # Sadece geçerli AGF verisi olan yarışları say
    agf_runners = [r for r in runners if r.get("agf") and r["agf"] > 0]
    if not agf_runners:
        return

    winner = next((r for r in runners if r.get("rank") == 1), None)
    if not winner:
        return

    fav = max(agf_runners, key=lambda r: r["agf"])
    fav_won = 1 if fav is winner else 0
    bucket = get_field_bucket(len(runners))

    global_races += 1
    global_fav_wins += fav_won

    c = city_stats[city]
    c["races"] += 1
    c["fav_wins"] += fav_won
    if winner.get("odds") and winner["odds"] > 1.0:
        c["winner_odds_sum"] += winner["odds"]

    f = field_stats[bucket]
    f["races"] += 1
    f["fav_wins"] += fav_won


def finalize_beta_multipliers(min_races: int = 40) -> dict:
    """
    Her şehir ve at sayısı grubu için Türkiye ortalamasına göre
    ölçülü Bayesian beta çarpanı üretir (0.85 - 1.12 bandında).
    """
    global_fav_rate = (global_fav_wins / global_races) if global_races > 0 else 0.30

    city_beta = {}
    city_report = {}
    for city, st in sorted(city_stats.items()):
        n = st["races"]
        if n < min_races:
            continue
        # Küçük örneklemleri Türkiye ortalamasına doğru yumuşat (Bayesian shrinkage)
        smoothed_rate = (st["fav_wins"] + 25.0 * global_fav_rate) / (n + 25.0)
        raw_mult = smoothed_rate / max(0.05, global_fav_rate)
        # Aşırı uçlara gitmemesi için yumuşak üs + güvenli bant
        mult = max(0.85, min(1.12, raw_mult ** 0.50))
        city_beta[city] = round(mult, 3)
        city_report[city] = {
            "races": n,
            "fav_win_rate": round(st["fav_wins"] / n, 3),
            "avg_winner_odds": round(st["winner_odds_sum"] / max(1, n), 2),
            "beta_mult": round(mult, 3),
        }

    field_size_beta = {}
    for bucket, st in sorted(field_stats.items()):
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
        "jockey_surface": defaultdict(lambda: [0, 0]),
        "trainer": defaultdict(lambda: [0, 0]),
        "dam_surface": defaultdict(lambda: [0, 0]),
    }

    if not RESULTS_DIR.exists():
        print(f"Klasör bulunamadı: {RESULTS_DIR}. Önce sonuç CSV'lerini buraya koyun.")
        return

    files = sorted(RESULTS_DIR.glob("*.csv"))
    for fp in files:
        parse_result_csv(fp, stats)

    if stats["total_runs"] == 0:
        print("İşlenecek sonuç satırı bulunamadı.")
        return

    global_p = stats["total_wins"] / stats["total_runs"]

    output = {
        "meta": {
            "files_processed": len(files),
            "total_runs": stats["total_runs"],
            "global_win_rate": round(global_p, 4),
        },
        # Flutter doğrudan bu sözlükleri okuyacak
        "jockey_surface": {},
        "trainer": {},
        "dam_surface": {},
    }

    for key, (w, n) in stats["jockey_surface"].items():
        if n >= 5:  # aşırı gürültüyü kesmek için minimum koşu
            output["jockey_surface"][key] = bayesian_rate(w, n, global_p, K_JOCKEY_SURFACE)

    for key, (w, n) in stats["trainer"].items():
        if n >= 5:
            output["trainer"][key] = bayesian_rate(w, n, global_p, K_TRAINER)

    for key, (w, n) in stats["dam_surface"].items():
        if n >= 3:
            output["dam_surface"][key] = bayesian_rate(w, n, global_p, K_DAM_SURFACE)


        
    cal = finalize_beta_multipliers()
    output["calibration"] = cal

    with open(OUTPUT_JSON, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(
        f"Tamamlandı: {OUTPUT_JSON} ({len(files)} dosya, "
        f"global kazanma oranı: %{global_p*100:.2f}, "
        f"kalibrasyon yarışı: {global_races})"
    )

  



if __name__ == "__main__":
    main()
