import datetime as dt
import json
import re
from pathlib import Path

import requests
from bs4 import BeautifulSoup

OUTPUT_JSON = Path("fg_tjk_workouts.json")
TJK_IDMAN_URL = "https://www.tjk.org/TR/YarisSever/Query/Page/IdmanIstatistikleri"

TR_TRANS = str.maketrans({
    "İ": "I", "I": "I", "ı": "I", "i": "I",
    "Ş": "S", "ş": "S",
    "Ğ": "G", "ğ": "G",
    "Ü": "U", "ü": "U",
    "Ö": "O", "ö": "O",
    "Ç": "C", "ç": "C",
})


def norm_horse_name(name: str) -> str:
    """Bültendeki at adıyla birebir eşleşmesi için sadeleştirir."""
    s = name.translate(TR_TRANS).upper().strip()
    s = re.sub(r"\b(SKG|SK|KG|DB|GKR|K|YP|BB|TGK|OG)\b", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def parse_time_to_seconds(time_str: str) -> float | None:
    """'0.24.5' veya '0:52.30' gibi idman derecelerini saniyeye çevirir."""
    if not time_str:
        return None
    m = re.search(r"(\d+)[.:](\d+)(?:[.,](\d+))?", time_str.strip())
    if not m:
        return None
    p1 = int(m.group(1))
    p2 = int(m.group(2))
    p3 = int(m.group(3)) if m.group(3) else 0
    return round(p1 * 60 + p2 + (p3 / (10 ** len(m.group(3))) if m.group(3) else 0), 2)


def parse_tjk_date(date_str: str) -> str | None:
    """'30.12.2026' -> '2026-12-30'"""
    m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", date_str.strip())
    if not m:
        return None
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"


def map_surface(pist_text: str) -> str:
    t = pist_text.lower()
    if "sentetik" in t:
        return "S"
    if "çim" in t or "cim" in t:
        return "Ç"
    return "K"


def compute_workout_bonus(workouts: list[dict], today: dt.date) -> dict | None:
    """Son 14 gündeki en iyi 400m ve 800m işleri bulup özet çıkarır."""
    recent = []
    for w in workouts:
        w_date = dt.date.fromisoformat(w["date"])
        days_ago = (today - w_date).days
        if 0 <= days_ago <= 14:
            recent.append((days_ago, w))

    if not recent:
        return None

    recent.sort(key=lambda x: x[0])
    latest_surface = recent[0][1].get("surface", "K")

    best_400 = min(
        (w["sec_400"] for _, w in recent if w.get("sec_400")),
        default=None,
    )
    best_800 = min(
        (w["sec_800"] for _, w in recent if w.get("sec_800")),
        default=None,
    )
    min_days = recent[0][0]

    return {
        "last_days_ago": min_days,
        "best_400": best_400,
        "best_800": best_800,
        "surface": latest_surface,
    }


def _pick_better_time(old_val: float | None, new_val: float | None) -> float | None:
    if old_val is None:
        return new_val
    if new_val is None:
        return old_val
    return min(old_val, new_val)


def fetch_raw_workouts() -> dict[str, list[dict]]:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
    }
    raw_by_horse: dict[str, list[dict]] = {}

    try:
        resp = requests.get(TJK_IDMAN_URL, headers=headers, timeout=25)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
    except Exception as e:
        print(f"TJK idman sayfası çekilemedi: {e}")
        return raw_by_horse

    rows = soup.select("table tbody tr")
    for tr in rows:
        cols = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
        if len(cols) < 16:
            continue

        horse_name = cols[0]
        if not horse_name:
            continue

        sec_800 = parse_time_to_seconds(cols[7]) if len(cols) > 7 else None
        sec_400 = parse_time_to_seconds(cols[9]) if len(cols) > 9 else None
        date_iso = parse_tjk_date(cols[12]) if len(cols) > 12 else None
        surface = map_surface(cols[15]) if len(cols) > 15 else "K"

        if not date_iso or (sec_400 is None and sec_800 is None):
            continue

        norm_name = norm_horse_name(horse_name)
        raw_by_horse.setdefault(norm_name, []).append(
            {
                "date": date_iso,
                "sec_400": sec_400,
                "sec_800": sec_800,
                "surface": surface,
            }
        )

    return raw_by_horse


def merge_and_save_workouts(new_raw_by_horse: dict[str, list[dict]], keep_days: int = 30):
    today = dt.date.today()
    existing: dict[str, dict] = {}
    old_meta = {}

    if OUTPUT_JSON.exists():
        try:
            old_data = json.loads(OUTPUT_JSON.read_text(encoding="utf-8"))
            old_meta = old_data.get("meta", {})
            existing = old_data.get("workouts", {})
        except Exception:
            existing = {}

    days_elapsed = 1
    if old_meta.get("updated"):
        try:
            prev_date = dt.date.fromisoformat(old_meta["updated"])
            days_elapsed = max(0, (today - prev_date).days)
        except Exception:
            days_elapsed = 1

    # 1. Eski kayıtları yaşlandır ve keep_days içindekileri tut
    merged: dict[str, dict] = {}
    for horse, info in existing.items():
        updated_days = info.get("last_days_ago", 99) + days_elapsed
        if updated_days <= keep_days:
            info["last_days_ago"] = updated_days
            merged[horse] = info

    # 2. Yeni çekilen idmanları daha iyi dereceleri koruyarak birleştir
    for horse_name, wlist in new_raw_by_horse.items():
        summary = compute_workout_bonus(wlist, today)
        if not summary:
            continue
        key = norm_horse_name(horse_name)
        old = merged.get(key)
        if old:
            merged[key] = {
                "last_days_ago": min(old.get("last_days_ago", 99), summary["last_days_ago"]),
                "best_400": _pick_better_time(old.get("best_400"), summary.get("best_400")),
                "best_800": _pick_better_time(old.get("best_800"), summary.get("best_800")),
                "surface": summary["surface"] if summary["last_days_ago"] <= old.get("last_days_ago", 99) else old.get("surface", "K"),
            }
        else:
            merged[key] = summary

    output = {
        "meta": {"updated": today.isoformat(), "horses": len(merged)},
        "workouts": merged,
    }
    OUTPUT_JSON.write_text(
        json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Birleştirildi ve kaydedildi: {OUTPUT_JSON} ({len(merged)} at, {keep_days}g pencere)")


def main():
    raw_by_horse = fetch_raw_workouts()
    if raw_by_horse:
        merge_and_save_workouts(raw_by_horse)
    else:
        print("Uyarı: Yeni idman verisi çekilemedi, mevcut dosya korunuyor.")


if __name__ == "__main__":
    main()
