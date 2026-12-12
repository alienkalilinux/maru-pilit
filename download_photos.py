import os
import requests

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "photos")
os.makedirs(STATIC_DIR, exist_ok=True)

# Источник фото: picsum.photos (бесплатные стоковые фотографии).
# Каждому варианту маникюра подставляется propria картинка (разный random).
# Примечание: это примерные фото. Замените их на реальные фото работ мастера,
# положив файлы с теми же именами в static/photos/.
PHOTOS = [
    {
        "file": "classic.jpg",
        "url": "https://picsum.photos/800/800?random=101",
        "service": "Классический маникюр",
    },
    {
        "file": "hardware.jpg",
        "url": "https://picsum.photos/800/800?random=102",
        "service": "Аппаратный маникюр",
    },
    {
        "file": "french.jpg",
        "url": "https://picsum.photos/800/800?random=103",
        "service": "Французский маникюр",
    },
    {
        "file": "design.jpg",
        "url": "https://picsum.photos/800/800?random=104",
        "service": "Маникюр с дизайном",
    },
    {
        "file": "gel.jpg",
        "url": "https://picsum.photos/800/800?random=105",
        "service": "Покрытие гель-лаком",
    },
]

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def download():
    print(f"Папка для фото: {STATIC_DIR}")
    downloaded = []
    for item in PHOTOS:
        path = os.path.join(STATIC_DIR, item["file"])
        print(f"\nСкачиваю {item['service']} -> {item['file']} ...")
        try:
            r = requests.get(item["url"], headers=HEADERS, timeout=30)
            r.raise_for_status()
            with open(path, "wb") as f:
                f.write(r.content)
            downloaded.append((item["service"], path, item["url"]))
            print(f"  OK: {path} ({len(r.content)} байт)")
        except Exception as e:
            print(f"  ОШИБКА: {e}")
    print(f"\nГотово. Скачано {len(downloaded)} из {len(PHOTOS)} фото.")
    return downloaded


if __name__ == "__main__":
    download()