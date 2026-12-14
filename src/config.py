import os
import random
from pathlib import Path


def _load_env_file() -> None:
    project_dir = Path(__file__).resolve().parent.parent
    candidates = (
        Path.cwd() / ".env",
        project_dir / ".env",
        project_dir.parent / ".env",
    )
    for env_file in dict.fromkeys(candidates):
        if not env_file.is_file():
            continue
        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            if key and key not in os.environ:
                os.environ[key] = value
        break


def _env_int(name: str, default: int, minimum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)).strip())
        return value if value >= minimum else default
    except (AttributeError, ValueError):
        return default


_load_env_file()

BASE_URL = "https://api.bookmate.yandex.net/api/v5"

MYBOOKS_DIR = Path("MyBooks")

MAX_CONCURRENT_DOWNLOADS = _env_int("YABOOK_MAX_CONCURRENT_DOWNLOADS", 3, 1)
MAX_AUDIO_DOWNLOADS = _env_int("YABOOK_MAX_AUDIO_DOWNLOADS", 6, 1)

DOWNLOAD_RETRY_ATTEMPTS = _env_int("YABOOK_DOWNLOAD_RETRY_ATTEMPTS", 3, 1)
DOWNLOAD_RETRY_DELAY = _env_int("YABOOK_DOWNLOAD_RETRY_DELAY", 2, 0)

TITLE_MAX_LENGTH = _env_int("YABOOK_TITLE_MAX_LENGTH", 60, 3)

UA = {
    1: "Samsung/Galaxy_A51 Android/12 Bookmate/6.66.0",
    2: "Huawei/P40_Lite Android/11 Bookmate/6.66.0",
    3: "OnePlus/Nord_N10 Android/10 Bookmate/6.66.0",
    4: "Google/Pixel_4a Android/9 Bookmate/6.66.0",
    5: "Oppo/Reno_4 Android/8 Bookmate/6.66.0",
    6: "Xiaomi/Redmi_Note_9 Android/10 Bookmate/6.66.0",
    7: "Motorola/Moto_G_Power Android/10 Bookmate/6.66.0",
    8: "Sony/Xperia_10 Android/10 Bookmate/6.66.0",
    9: "LG/Velvet Android/10 Bookmate/6.66.0",
    10: "Realme/6_Pro Android/10 Bookmate/6.66.0",
}

HEADERS = {
    "app-user-agent": UA[random.randint(1, 10)],
    "auth-token": "",
    "user-agent": "",
}

URLS = {
    "series_parts": f"{BASE_URL}/series/{{uuid}}/parts?per_page=50",
    "books_info": f"{BASE_URL}/books/{{uuid}}",
    "audiobooks_info": f"{BASE_URL}/audiobooks/{{uuid}}",
    "comicbooks_info": f"{BASE_URL}/comicbooks/{{uuid}}",
    "book_content": f"{BASE_URL}/books/{{uuid}}/content/v4",
    "audiobook_playlist": f"{BASE_URL}/audiobooks/{{uuid}}/playlists.json",
    "comicbook_meta": f"{BASE_URL}/comicbooks/{{uuid}}/metadata.json",
    "author_books": f"{BASE_URL}/authors/{{uuid}}/books?role=author&per_page=50",
    "author_audiobooks": f"{BASE_URL}/authors/{{uuid}}/audiobooks?role=author&per_page=50",
    "author_comicbooks": f"{BASE_URL}/authors/{{uuid}}/comicbooks?role=author&per_page=50",
}