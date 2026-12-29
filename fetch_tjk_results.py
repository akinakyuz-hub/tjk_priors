import datetime as dt
import time
import urllib.request
from pathlib import Path

RESULTS_DIR = Path("tjk_results")
RESULTS_DIR.mkdir(parents=True, exist_ok=True)

# TJK'nın en sık yarış yapılan hipodromları (tarihe göre CSV indirir; o gün yarış yoksa boş/404 döner)
CITIES = [
    ("Adana", "Adana"),
    ("Ankara", "Ankara"),
    ("Antalya", "Antalya"),
    ("Bursa", "Bursa"),
    ("Diyarbakir", "Diyarbakır"),
    ("Elazig", "Elazığ"),
    ("Istanbul", "İstanbul"),
    ("Izmir", "İzmir"),
    ("Kocaeli", "Kocaeli"),
    ("Sanliurfa", "Şanlıurfa"),
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}


def download_day(target_date: dt.date):
    date_path = target_date.strftime("%Y/%Y-%m-%d")
    date_file = target_date.strftime("%d.%m.%Y")
    saved = 0

    for url_city, file_city in CITIES:
        out_path = RESULTS_DIR / f"{date_file}-{file_city}-GunlukYarisSonuclari-TR.csv"
        if out_path.exists() and out_path.stat().st_size > 200:
            continue

        # TJK resmi CDN sonuç CSV yolu
        url = f"https://medya-cdn.tjk.org/raporftp/TJKPDF/{date_path}/CSV/GunlukYarisSonuclari/{date_file}-{url_city}-GunlukYarisSonuclari-TR.csv"
        req = urllib.request.Request(url, headers=HEADERS)

        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = resp.read()
                if len(data) > 200 and b"At " in data:
                    out_path.write_bytes(data)
                    print(f"[İNDİRİLDİ] {out_path.name}")
                    saved += 1
        except Exception:
            # O gün o şehirde yarış yoksa veya 404 dönerse sessizce geç
            pass

        time.sleep(0.15)  # TJK sunucusunu yormamak için küçük bekleme

    return saved


def main():
    # Örnek: Son 30 günü çek (tüm yıl için days=365 yapabilirsin)
    days_back = 365
    today = dt.date.today()
    total_saved = 0

    for i in range(1, days_back + 1):
        d = today - dt.timedelta(days=i)
        total_saved += download_day(d)

    print(f"\nToplam {total_saved} yeni sonuç CSV dosyası '{RESULTS_DIR}' klasörüne indirildi.")


if __name__ == "__main__":
    main()
