import os
import random
import socket
from pathlib import Path
from urllib.parse import urlsplit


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


def _env_float(name: str, default: float, minimum: float) -> float:
    try:
        value = float(os.getenv(name, str(default)).strip())
        return value if value >= minimum else default
    except (AttributeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_bool(name: str, default: bool = False) -> bool:
    """Read a boolean environment setting after loading the project .env."""
    return _env_bool(name, default)


def get_auth_token_env() -> str:
    """Read the configured authentication token."""
    return os.getenv("YABOOK_AUTH_TOKEN", "").strip()


def set_auth_token_env(token: str) -> None:
    os.environ["YABOOK_AUTH_TOKEN"] = token


def set_json_events_enabled(enabled: bool) -> None:
    os.environ["YABOOK_JSON_EVENTS"] = "1" if enabled else "0"


def validate_storage_config() -> None:
    if STORAGE_BACKEND not in {"local", "s3"}:
        raise ValueError("YABOOK_STORAGE_BACKEND must be 'local' or 's3'")
    if STORAGE_BACKEND == "s3":
        required = {
            "YABOOK_S3_ENDPOINT_URL": S3_ENDPOINT_URL,
            "YABOOK_S3_BUCKET": S3_BUCKET,
            "YABOOK_S3_ACCESS_KEY": S3_ACCESS_KEY,
            "YABOOK_S3_SECRET_KEY": S3_SECRET_KEY,
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise ValueError("Missing S3 configuration: " + ", ".join(missing))
        if not S3_ENDPOINT_URL.startswith(("https://", "http://")):
            raise ValueError("YABOOK_S3_ENDPOINT_URL must be an HTTP(S) URL")


def validate_startup_config() -> None:
    """Validate the selected storage backend and local download server."""
    validate_storage_config()
    if STORAGE_BACKEND != "local":
        return

    parsed = urlsplit(PUBLIC_SERVER)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("PUBLIC_SERVER must be a valid HTTP(S) base URL")

    loopback_hosts = {"localhost", "127.0.0.1", "::1"}
    if parsed.hostname.lower() not in loopback_hosts:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            with socket.create_connection((parsed.hostname, port), timeout=3):
                pass
        except OSError as exc:
            raise ValueError(
                f"PUBLIC_SERVER is not reachable at {parsed.hostname}:{port}"
            ) from exc


_load_env_file()

BASE_URL = "https://api.bookmate.yandex.net/api/v5"

SUPPORTED_LANGUAGES = ("ru", "en")
DEFAULT_LANGUAGE = os.getenv("YABOOK_LANG", "en").strip().lower()
if DEFAULT_LANGUAGE not in SUPPORTED_LANGUAGES:
    DEFAULT_LANGUAGE = "en"

MAX_TASKS = _env_int("YABOOK_MAX_TASKS", 200, 1)
TASK_DB_PATH = Path(
    os.getenv("YABOOK_TASK_DB", "data/tasks.sqlite3").strip()
    or "data/tasks.sqlite3"
)

STORAGE_BACKEND = os.getenv("YABOOK_STORAGE_BACKEND", "local").strip().lower()
PUBLIC_SERVER = os.getenv("PUBLIC_SERVER", "http://localhost:8000").strip().rstrip("/")
S3_ENDPOINT_URL = os.getenv("YABOOK_S3_ENDPOINT_URL", "").strip().rstrip("/")
S3_BUCKET = os.getenv("YABOOK_S3_BUCKET", "").strip()
S3_ACCESS_KEY = os.getenv("YABOOK_S3_ACCESS_KEY", "").strip()
S3_SECRET_KEY = os.getenv("YABOOK_S3_SECRET_KEY", "").strip()
S3_REGION = os.getenv("YABOOK_S3_REGION", "ru1").strip() or "ru1"
S3_PREFIX = os.getenv("YABOOK_S3_PREFIX", "books").strip().strip("/")
S3_PRESIGNED_URL_TTL = min(
    _env_int("YABOOK_S3_PRESIGNED_URL_TTL", 86400, 60), 604800
)

MYBOOKS_DIR = Path(os.getenv("YABOOK_DOWNLOAD_DIR", "MyBooks").strip() or "MyBooks")
FILE_RETENTION_DAYS = _env_int("YABOOK_FILE_RETENTION_DAYS", 0, 0)

MAX_CONCURRENT_DOWNLOADS = _env_int("YABOOK_MAX_CONCURRENT_DOWNLOADS", 3, 1)
MAX_CONCURRENT_FFPROBES = min(
    _env_int("YABOOK_MAX_CONCURRENT_FFPROBES", 2, 1), 8
)

DOWNLOAD_RETRY_ATTEMPTS = _env_int("YABOOK_DOWNLOAD_RETRY_ATTEMPTS", 3, 1)
DOWNLOAD_RETRY_DELAY = _env_int("YABOOK_DOWNLOAD_RETRY_DELAY", 2, 0)

TITLE_MAX_LENGTH = _env_int("YABOOK_TITLE_MAX_LENGTH", 60, 3)

HTTP_TIMEOUT = _env_float("YABOOK_HTTP_TIMEOUT", 120.0, 1.0)
LOG_LEVEL = os.getenv("YABOOK_LOG_LEVEL", "INFO").strip().upper()
LOG_JSON = _env_bool("YABOOK_LOG_JSON", True)
FFMPEG_TIMEOUT = _env_float("YABOOK_FFMPEG_TIMEOUT", 1800.0, 1.0)
PAGE_SIZE = _env_int("YABOOK_PAGE_SIZE", 50, 1)
DOWNLOAD_CHUNK_SIZE = _env_int("YABOOK_DOWNLOAD_CHUNK_SIZE", 1024 * 512, 1)
AUDIO_CHUNK_SIZE = _env_int("YABOOK_AUDIO_CHUNK_SIZE", 10 * 1024 * 1024, 1)
MAX_HTTP_CONNECTIONS = _env_int("YABOOK_MAX_HTTP_CONNECTIONS", 10, 1)
MAX_KEEPALIVE_CONNECTIONS = _env_int("YABOOK_MAX_KEEPALIVE_CONNECTIONS", 5, 1)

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
