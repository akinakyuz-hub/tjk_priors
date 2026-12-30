import datetime as dt
import json
import re
from pathlib import Path

OUTPUT_JSON = Path("fg_tjk_workouts.json")


def norm_horse_name(name: str) -> str:
    """Bültendeki at adıyla birebir eşleşmesi için sadeleştirir."""
    s = name.upper().strip()
    s = re.sub(r"\b(SKG|SK|KG|DB|GKR|K|YP|BB|TGK|OG)\b", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def parse_time_to_seconds(time_str: str) -> float | None:
    """'0.24.5' veya '0:52.30' gibi idman derecelerini saniyeye çevirir."""
    m = re.search(r"(\d+)[.:](\d+)(?:[.,](\d+))?", time_str.strip())
    if not m:
        return None
    p1 = int(m.group(1))
    p2 = int(m.group(2))
    p3 = int(m.group(3)) if m.group(3) else 0
    # 0.24.5 -> 24.5 sn, 1.05.2 -> 65.2 sn
    return round(p1 * 60 + p2 + (p3 / (10 ** len(m.group(3))) if m.group(3) else 0), 2)


def compute_workout_bonus(workouts: list[dict], today: dt.date) -> dict | None:
    """
    Son 14 gündeki en iyi 400m ve 800m işleri bulup
    sadece temiz ve güncel olanlara özet çıkarır.
    """
    recent = []
    for w in workouts:
        w_date = dt.date.fromisoformat(w["date"])
        days_ago = (today - w_date).days
        if 0 <= days_ago <= 14:
            recent.append((days_ago, w))

    if not recent:
        return None

    best_400 = min(
        (w["sec_400"] for _, w in recent if w.get("sec_400")),
        default=None,
    )
    best_800 = min(
        (w["sec_800"] for _, w in recent if w.get("sec_800")),
        default=None,
    )
    min_days = min(d for d, _ in recent)

    return {
        "last_days_ago": min_days,
        "best_400": best_400,
        "best_800": best_800,
        "surface": recent[0][1].get("surface", "K"),
    }


def save_workouts_json(raw_by_horse: dict[str, list[dict]]):
    today = dt.date.today()
    output = {
        "meta": {"updated": today.isoformat(), "horses": 0},
        "workouts": {},
    }

    for horse_name, wlist in raw_by_horse.items():
        summary = compute_workout_bonus(wlist, today)
        if summary:
            output["workouts"][norm_horse_name(horse_name)] = summary

    output["meta"]["horses"] = len(output["workouts"])
    OUTPUT_JSON.write_text(
        json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Kaydedildi: {OUTPUT_JSON} ({output['meta']['horses']} at)")
    def fetch_raw_workouts() -> dict[str, list[dict]]:
    # TODO: İleride TJK idman sayfasından/CSV'den gerçek veriyi buraya çekeceksin.
    # Şimdilik boru hattının (GitHub Actions -> JSON) sorunsuz çalıştığını doğrulamak için örnek veri.
    today = dt.date.today().isoformat()
    return {
        "MUKATOVİÇ": [
            {
                "date": today,
                "sec_400": 26.2,
                "sec_800": 54.8,
                "surface": "S",
            }
        ]
    }


def main():
    raw_by_horse = fetch_raw_workouts()
    save_workouts_json(raw_by_horse)


if __name__ == "__main__":
    main()
