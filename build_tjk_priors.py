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


def parse_result_csv(path: Path, stats: dict):
    """Tek bir TJK sonuç CSV dosyasını okuyup sayaçları günceller."""
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        lines = [line.strip() for line in f if line.strip()]

    current_surface = "K"
    in_race = False

    for line in lines:
        cols = [c.strip() for c in line.split(";")]
        upper = line.upper()

        if re.match(r"^\d+\.\s*(KOSU|KOŞU)", upper):
            current_surface = detect_surface(line)
            in_race = True
            continue

        if not in_race:
            continue

        # Sonuç CSV'sinde ilk sütun sıralama (1, 2, 3...) veya at no olur;
        # TJK formatında sonuç satırı en az 10 sütunludur.
        if len(cols) >= 10 and re.match(r"^\d+$", cols[0]):
            if "(KOŞMAZ)" in upper or "(KOSMAZ)" in upper:
                continue

            rank = int(cols[0])
            is_win = 1 if rank == 1 else 0

            # Sütun indeksleri TJK CSV başlığına göre (Orijin(Anne)=4, Jokey=6, Antrenör=8)
            dam = norm_key(cols[4]) if len(cols) > 4 else ""
            jockey = norm_key(cols[6]) if len(cols) > 6 else ""
            trainer = norm_key(cols[8]) if len(cols) > 8 else ""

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


def bayesian_rate(wins: int, runs: int, prior_p: float, k: float) -> float:
    return round((wins + k * prior_p) / (runs + k), 4)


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

    with open(OUTPUT_JSON, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"Tamamlandı: {OUTPUT_JSON} ({len(files)} dosya, global kazanma oranı: %{global_p*100:.2f})")


if __name__ == "__main__":
    main()