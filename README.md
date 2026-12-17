# Yandex Books Downloader

**Language:** English | [Russian](README_RU.md)

A downloader for books, audiobooks, comics, series, and authors from Yandex Books.

## Quick start

The recommended Docker setup is managed through `make`:

```bash
make setup
make auth
make up
```

`make setup` creates a local `.venv` and installs dependencies.
`make auth` opens Yandex OAuth and saves the token as `YABOOK_AUTH_TOKEN` in
the project `.env` file. The file is created with owner-only permissions
(`0600`) and is excluded from Git and the Docker build context. You can also
set `YABOOK_AUTH_TOKEN` in your environment when running the application.
Tokens are no longer read from `token.txt`; delete any old copy you created.
`make up` builds the Docker image and starts the API service.

Download a resource through the one-off CLI container:

```bash
make cli ARGS="--min_bitrate https://books.yandex.ru/audiobooks/UUID"
```

Example:

```bash
make cli ARGS="https://books.yandex.ru/books/dvorets-iz-zolota-i-slez-Poa4BeRq"
```

Quote URLs that contain `?` or `&`, especially in zsh:

```bash
docker compose run --rm yabooks python main.py --json-events --min_bitrate \
  "https://books.yandex.ru/audiobooks/dyhanie-C4duQT3G?utm_place=post_sliderD"
```

After downloading, files appear in [MyBooks](MyBooks). For Docker downloads,
this is mounted from `./MyBooks` on the host.

Useful container commands:

```bash
make restart   # Apply updated .env values
make status    # Show container status
make logs      # Follow container logs
make down      # Stop and remove the container
```

## JSON progress events

Use `--json-events` or set `YABOOK_JSON_EVENTS=1` for a machine-readable,
line-oriented protocol. In this mode, stdout contains only JSON lines. Rich
console output and application logs are excluded from stdout by default.
Use `--include-logs` or set `YABOOK_INCLUDE_LOGS=1` to include HTTP/application
logs on stderr.

## Logging

The standard application logger uses JSON format by default. It can be
initialized without arguments:

```python
from src.utils.logger import setup_logger

setup_logger()
```

To use the readable text format instead:

```python
setup_logger(log_json=False)
```

Log messages and user-facing localization use English by default.

Example events:

```json
{"event":"progress","stage":"reading_info"}
{"event":"progress","stage":"downloading_chapters","done":12,"total":40}
{"event":"progress","stage":"merging_audiobook"}
{"event":"console","level":"info","message":"Detected type: audiobook"}
{"event":"console","level":"warning","message":"Retrying download Chapter 02"}
{"event":"console","level":"error","message":"Error downloading Chapter 01"}
{"level":"INFO","logger":"httpx","message":"HTTP Request: GET https://api.bookmate.yandex.net/api/v5/audiobooks/UUID"}
{"event":"completed","file_path":"/app/MyBooks/Author/Book.m4b","size_bytes":123456}
{"event":"failed","error":"Could not create M4B file"}
```

### JSON event reference

| Event | Status / fields | Meaning |
|---|---|---|
| `progress` | `stage=reading_info` | Resource metadata is being read |
| `progress` | `stage=downloading_chapters`, `done`, `total` | Chapter download progress |
| `progress` | `stage=merging_audiobook` | FFmpeg merge has started |
| `storage_uploading` | `storage_backend=s3` | Finished file is being uploaded to S3 |
| `progress` | `stage=downloading`, `done`, `total` | Download progress for books and comics |
| `progress` | `stage=merging` | Generic merge stage for non-audiobook resources |
| `console` | `level=info\|warning\|error`, `message` | Console text in the JSON protocol |
| HTTP/application log | `timestamp`, `level`, `logger`, `message` | Standard logger line |
| `download_lifecycle` | `kind=page`, `status=start\|finish`, `page`, `url` | API page download lifecycle |
| `download_lifecycle` | `kind=chapter`, `status=start\|finish`, `number`, `chapter`, `success`, `bytes` | Chapter download lifecycle |
| `download_lifecycle` | `kind=merge`, `status=start\|finish`, `chapters`, `success`, `file_path`, `size_bytes` | M4B merge lifecycle |
| `download_lifecycle` | `kind=audiobook`, `status=finish`, `success`, `title`, `file_path`, `size_bytes`, `message` | Final audiobook download result |
| `chapter_started` | `number`, `chapter` | A chapter download attempt sequence started |
| `chapter_retry` | `number`, `chapter`, `attempt`, `error` | A chapter download retry started |
| `chapter_completed` | `number`, `chapter`, `bytes` | A chapter downloaded successfully |
| `chapter_failed` | `number`, `chapter` | A chapter failed after retries |
| `chapter_speed` | `number`, `chapter`, download and average speed fields | Chapter transfer statistics |
| `merge_started` | `chapters` | FFmpeg merge started |
| `merge_progress` | `phase`, elapsed time, output size, and FFmpeg output time/percent when available | Merge heartbeat, emitted every 10 seconds |
| `merge_completed` | `file_path`, `size_bytes` | FFmpeg merge completed |
| `completed` | `file_path`, `download_url`, `object_key`, `size_bytes` | Download and selected storage operation completed |
| `failed` | `error` | Download failed |

Every chapter and API page has a pair of JSON lifecycle records: `status=start`
followed by `status=finish`. A merge also has a start/finish pair. Finish
records contain `success=true` or `success=false`; failed finish records include
an `error` field.

## Authorization

```bash
make setup
make auth
```

`make setup` creates a local `.venv` and installs dependencies.
`make auth` opens Yandex OAuth and saves the token to `.env`.

The following settings can also be set in `.env`; their defaults match the
application defaults:

```env
YABOOK_MAX_CONCURRENT_DOWNLOADS=3
YABOOK_MAX_CONCURRENT_FFPROBES=2
YABOOK_DOWNLOAD_RETRY_ATTEMPTS=3
YABOOK_DOWNLOAD_RETRY_DELAY=2
YABOOK_TITLE_MAX_LENGTH=60
YABOOK_DOWNLOAD_DIR=MyBooks
YABOOK_FILE_RETENTION_DAYS=0
YABOOK_STORAGE_BACKEND=local
PUBLIC_SERVER=http://localhost:8000
YABOOK_S3_ENDPOINT_URL=https://s3.ru1.storage.beget.cloud
YABOOK_S3_BUCKET=
YABOOK_S3_ACCESS_KEY=
YABOOK_S3_SECRET_KEY=
YABOOK_S3_REGION=ru1
YABOOK_S3_PREFIX=books
YABOOK_S3_PRESIGNED_URL_TTL=86400
YABOOK_HTTP_TIMEOUT=120
YABOOK_LOG_LEVEL=INFO
YABOOK_LOG_JSON=1
YABOOK_FFMPEG_TIMEOUT=1800
YABOOK_PAGE_SIZE=50
YABOOK_DOWNLOAD_CHUNK_SIZE=524288
YABOOK_AUDIO_CHUNK_SIZE=10485760
YABOOK_MAX_HTTP_CONNECTIONS=10
YABOOK_MAX_KEEPALIVE_CONNECTIONS=5
YABOOK_MAX_TASKS=200
YABOOK_TASK_DB=/app/data/tasks.sqlite3
YABOOK_UID=1000
YABOOK_GID=1000
```

`YABOOK_MAX_CONCURRENT_FFPROBES` controls parallel chapter-duration probes when
the playlist does not provide durations. It defaults to `2` and accepts values
from `1` to `8`.

## Docker

Use Docker Compose from the repository root after authorization:

```bash
docker compose build
docker compose run --rm yabooks python main.py --json-events --min_bitrate \
  "https://books.yandex.ru/audiobooks/UUID"
```

FFmpeg and ffprobe are installed in the image. Downloads are stored in
`YaBooks_downloader/MyBooks`.

## API server

Docker Compose starts FastAPI on `http://127.0.0.1:8000` by default. You can
change the host port with `YABOOK_API_PORT` in `.env`.
Set `YABOOK_FILE_RETENTION_DAYS` to a positive number to delete files older
than that many days from `MyBooks`. Cleanup runs on each CLI start, at API
startup, and daily while the API is running. The default `0` disables
automatic deletion. File age is based on modification time.
This setting only removes local files; S3 objects are retained according to
the bucket's own lifecycle policy. In S3 mode the local final file is removed
immediately after a successful upload.
Set `YABOOK_STORAGE_BACKEND=s3` to upload finished files to S3. Downloading,
EPUB/CBZ generation, and audiobook merging still happen locally; after a
successful upload, the local final file is removed. Set the endpoint, bucket,
access key, and secret key in `.env`. Beget uses region `ru1` and endpoint
`https://s3.ru1.storage.beget.cloud`. Set `PUBLIC_SERVER` to the externally
reachable base URL of this API (for example, `https://books.example.com`). Both
storage backends return a stable download URL under `PUBLIC_SERVER`. For S3
items, the download endpoint redirects to a fresh private presigned URL, valid
for `YABOOK_S3_PRESIGNED_URL_TTL` seconds (default 24 hours, maximum 7 days).
Keep the bucket private and protect `.env`. During transfer the API task status
is `uploading`; the completed event and task result include the stable
`download_url` and S3 `object_key` when applicable.
At API startup, local mode checks that the `PUBLIC_SERVER` host and port accept
connections. Loopback addresses such as `localhost` are skipped because the API
is not listening yet during its own startup. S3 mode checks that all required
S3 settings are present and does not check `PUBLIC_SERVER`.
Every finished file is recorded in one SQLite catalog on the persistent Docker
volume, whether it is stored locally or in S3. On startup, existing local
EPUB/CBZ/M4B files are indexed too. Browse it with
`GET /library?limit=50&offset=0`; entries include an `object_id`, backend, title,
format, size, save time, and structured `authors`, `narrators`, `genres`,
`series`, `original_year`, `content_type`, and `language` fields. Filter by any
combination with query parameters `author`, `narrator`, `genre`, `series`,
`original_year`, `content_type`, and `language`; names are matched case
insensitively. Request a URL at
`GET /library/{object_id}/link`: both backends return the stable `PUBLIC_SERVER`
download URL. S3 objects remain in the bucket
until manually deleted or removed by a lifecycle policy.
The SQLite catalog separates downloaded files (`library_items`) from resource
metadata (`library_resources`). People, genres, and series have lookup tables
(`library_people`, `library_genres`, `library_series`) and resource link tables
(`library_resource_people`, `library_resource_genres`,
`library_resource_series`). The full extracted source metadata is retained as
`library_resources.metadata_json` and returned as `metadata` in the API.
Task records and progress events are stored in the persistent Docker volume
`yabooks_data` and survive container recreation. Tasks that were queued are
reloaded after startup; a task interrupted while running is marked failed and
must be submitted again. `docker compose down -v` removes this task history.
The API accepts `ru` and `en` for `lang`; unsupported values fall back to a
valid `YABOOK_LANG`, or `en` if that setting is also unsupported.

### Shared Docker network for external clients

Other containers, such as a Telegram bot, can use the downloader API when they
are attached to the same Docker network. The `yabooks` service joins
`yabooks-net`, which this Compose project creates automatically when started:

```yaml
services:
  yabooks:
    # remaining configuration
    networks:
      - yabooks-net
    ports:
      - "127.0.0.1:${YABOOK_API_PORT:-8000}:8000"

networks:
  yabooks-net:
    name: yabooks-net
```

In the other project's Compose file, declare the same network as external:

```yaml
services:
  bot:
    # remaining configuration
    networks:
      - yabooks-net
    environment:
      YABOOK_API_URL: http://yabooks:8000

networks:
  yabooks-net:
    external: true
    name: yabooks-net
```

Start the downloader Compose project first so it creates the network, then
start the client project. Containers can reach the API at
`http://yabooks:8000`, using the downloader service name. They do not need the
container name `yabooks-worker` or `localhost` for this connection.

The published port `127.0.0.1:${YABOOK_API_PORT:-8000}:8000` is for access from
the Docker host; container-to-container traffic uses the shared network. Changing
the host port does not change the internal address `http://yabooks:8000`.

Compose creates the network when the downloader project starts, so no separate
network creation command is needed. Do not remove the network while other
Compose projects use it.

Create a download task:

```bash
curl -X POST http://127.0.0.1:8000/tasks \
  -H "Content-Type: application/json" \
  -d '{"url":"https://books.yandex.ru/books/UUID","lang":"en","min_bitrate":false,"max_bitrate":false}'
```

The response contains a `task_id`. Check its status or subscribe to events:

```bash
curl http://127.0.0.1:8000/tasks/TASK_ID
curl -N http://127.0.0.1:8000/tasks/TASK_ID/events
curl 'http://127.0.0.1:8000/library?limit=50&offset=0'
curl http://127.0.0.1:8000/library/OBJECT_ID/link
```

Interactive API documentation is available at
`http://127.0.0.1:8000/docs`.

## Windows setup

UV is recommended for managing the Python environment:

```powershell
powershell -c "irm https://astral.sh/uv/install.ps1 | iex"
uv python install 3.14
uv python pin 3.14
```

Clone the repository, create a virtual environment, and install dependencies:

```powershell
git clone https://github.com/Rennats/YaBooks_downloader.git
cd YaBooks_downloader
uv venv
.venv\Scripts\Activate.ps1
uv pip install -r requirements.txt
```

For audiobooks, FFmpeg must be available on the system:

```powershell
winget install ffmpeg
```

## Running the script

```bash
python main.py [OPTIONS] [UUID_OR_URL]
```

Optional parameters:

- `--lang ru|en`: Interface language. `en` is used by default.
- `--lang=ru` and `--lang=en`: Alternative syntax for selecting the interface language.
- `--max_bitrate`: Download audiobooks at maximum quality.
- `--min_bitrate`: Download audiobooks at minimum quality.
- `--metadata-only`: Return only resource metadata and do not download files.
- `--metadata-format json|text`: Choose metadata output format. JSON is used by default.
- `--json-events`: Emit machine-readable JSON progress events.

Metadata-only examples:

```bash
python main.py --metadata-only https://books.yandex.ru/books/UUID
python main.py --metadata-only --metadata-format text https://books.yandex.ru/audiobooks/UUID
docker compose run --rm yabooks python main.py --metadata-only \
  "https://books.yandex.ru/books/UUID"
```

The language can also be set through the environment:

```env
YABOOK_LANG=en
```

The command-line `--lang` parameter takes precedence over `YABOOK_LANG`.

Supported links:

- Book: `https://books.yandex.ru/books/UUID`
- Audiobook: `https://books.yandex.ru/audiobooks/UUID`
- Comic: `https://books.yandex.ru/comicbooks/UUID`
- Series: `https://books.yandex.ru/series/UUID`
- Author: `https://books.yandex.ru/authors/UUID`

Examples:

```bash
python main.py AbCd1234
python main.py --min_bitrate https://books.yandex.ru/audiobooks/AbCd1234
python main.py
```

Running the script without a URL opens interactive mode.

## Download folder

Downloads are written to `MyBooks`, under the author name. Series are placed
in series subfolders, while books without a series are placed directly in the
author folder.

Audiobooks are saved as M4B files. Their metadata includes the title, author,
narrator, publication year, and chapter markers.
