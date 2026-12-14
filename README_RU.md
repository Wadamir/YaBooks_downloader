# Yandex Books downloader

**Language:** [English](README.md) | **Russian**

## JSON progress events

Use `--json-events` or set `YABOOK_JSON_EVENTS=1` for a machine-readable
line-oriented protocol. JSON lines are written to stdout; human-readable
Rich output is written to stderr.

## Логирование

Стандартный logger приложения по умолчанию использует формат JSON. Для
инициализации достаточно вызвать его без аргументов:

```python
from src.utils.logger import setup_logger

setup_logger()
```

Для текстового формата логов используйте явный параметр:

```python
setup_logger(log_json=False)
```

Сообщения логов и интерфейс по умолчанию используют английский язык.

Example events:

```json
{"event":"progress","stage":"reading_info"}
{"event":"progress","stage":"downloading_chapters","done":12,"total":40}
{"event":"progress","stage":"merging_audiobook"}
{"event":"completed","file_path":"/app/MyBooks/Author/Book.m4b","size_bytes":123456}
{"event":"failed","error":"Could not create M4B file"}
```

Docker build and run:

```bash
docker build -t yabook-downloader YaBooks_downloader
docker run --rm -v /opt/yabook:/app/MyBooks -e YABOOK_AUTH_TOKEN='ваш-токен' \
  yabook-downloader --json-events --min_bitrate \
  https://books.yandex.ru/audiobooks/UUID
```

Docker Compose (run from the directory containing `docker-compose.yml`):

```bash
cp .env.example .env
# Добавьте YABOOK_AUTH_TOKEN в .env
docker compose build
docker compose run --rm yabooks --json-events --min_bitrate \
  https://books.yandex.ru/audiobooks/UUID
```

FFmpeg and ffprobe are installed inside the image. The download folder is
mounted at `YaBooks_downloader/MyBooks`. The authorization token is read from
`YABOOK_AUTH_TOKEN` in `.env`.

Дополнительные параметры в `.env` имеют те же значения по умолчанию:

```env
YABOOK_MAX_CONCURRENT_DOWNLOADS=3
YABOOK_DOWNLOAD_RETRY_ATTEMPTS=3
YABOOK_DOWNLOAD_RETRY_DELAY=2
YABOOK_TITLE_MAX_LENGTH=60
YABOOK_LANG=en
YABOOK_JSON_EVENTS=0
YABOOK_DOWNLOAD_DIR=MyBooks
YABOOK_HTTP_TIMEOUT=120
YABOOK_LOG_LEVEL=INFO
YABOOK_LOG_JSON=1
YABOOK_FFMPEG_TIMEOUT=1800
YABOOK_PAGE_SIZE=50
YABOOK_DOWNLOAD_CHUNK_SIZE=524288
YABOOK_AUDIO_CHUNK_SIZE=10485760
YABOOK_MAX_HTTP_CONNECTIONS=10
YABOOK_MAX_KEEPALIVE_CONNECTIONS=5
```
## Инструкция по установке среды запуска скрипта (для Windows):
1. Предлагаю к использованию UV — сверхбыстрый менеджер Python от компании Astral.
Установка из PowerShell: *powershell -c "irm https://astral.sh/uv/install.ps1 | iex"*
2. Установите стабильную версию Python:
*uv python install 3.14*
3. Сделайте её версией по умолчанию для всех проектов:
*uv python pin 3.14*
4. Перейдите в папку, в которую будет склонирован репозиторий скрипта.
Склонируйте репозиторий с гитхаба и перейдите в его папку:
*git clone https://github.com/Rennats/YaBooks_downloader.git
cd YaBooks_downloader*
5. Создайте виртуальное окружение с помощью UV:
*uv venv*
6. Активируйте окружение в Windows:
В PowerShell: *.venv\Scripts\Activate.ps1*
В CMD: *.venv\Scripts\activate.bat*
7. Установите библиотеки из файла зависимостей:
*uv pip install -r requirements.txt*
8. Для загрузки аудиокниг требуется установленный в системе FFmpeg (https://www.ffmpeg.org/download.html)
Для Windows 10/11 удобно его установить командой в PowerShell: *winget install ffmpeg*

## Запуск скрипта:
1. Активируйте окружение в Windows:
В PowerShell: *.venv\Scripts\Activate.ps1*
В CMD: *.venv\Scripts\activate.bat*
2. Запустите скрипт:
*python main.py [ПАРАМЕТРЫ] [ССЫЛКА]*
__Параметры (необязательные):__
  *--lang ru|en*&ensp;&ensp;&ensp;Язык интерфейса (`en` используется по умолчанию)
  *--lang=ru*&ensp;&ensp;&ensp;&ensp;Альтернативный способ выбрать русский язык
  *--lang=en*&ensp;&ensp;&ensp;&ensp;Альтернативный способ выбрать английский язык
  *--max_bitrate*&ensp;&ensp;&ensp;Загрузка аудиокниг в максимальном качестве
  *--min_bitrate*&ensp;&ensp;&ensp;Загрузка аудиокниг в минимальном качестве
  *--metadata-only*&ensp;&ensp;&ensp;Только получение метаданных без скачивания файлов
  *--json-events*&ensp;&ensp;&ensp;Вывод прогресса в формате JSON

Язык интерфейса также можно задать переменной окружения:

```env
YABOOK_LANG=ru
```

Параметр командной строки `--lang` имеет приоритет над переменной `YABOOK_LANG`.
__Ссылка может быть на:__
  книгу&ensp;&ensp;&ensp;&ensp;&ensp;&ensp;&ensp; - https://books.yandex.ru/books/UUID
  аудиокнигу&ensp;&ensp;&ensp; - https://books.yandex.ru/audiobooks/UUID
  комикс&ensp;&ensp;&ensp;&ensp;&ensp;&ensp; - https://books.yandex.ru/comicbooks/UUID
  серию&ensp;&ensp;&ensp;&ensp;&ensp;&ensp; - https://books.yandex.ru/series/UUID
  автора&ensp;&ensp;&ensp;&ensp;&ensp;&ensp; - https://books.yandex.ru/authors/UUID
__Примеры:__
  *python main.py AbCd1234*
  *python main.py --min_bitrate https://books.yandex.ru/audiobooks/AbCd1234*
  *python main.py (интерактивный режим)*

## Авторизация в ваш аккаунт Яндекс
Для доступа к книгам используется токен, для получения которого необходима авторизация
![Авторизация](https://github.com/kettle017/RU_Bookmate_downloader/assets/37309120/bb3453eb-5d44-4410-b2e1-05193c88333e)

## Скачанные книги
Скачанные в процессе работы книги загружаются в папку `MyBooks`, указанную по умолчанию в переменной `YABOOK_DOWNLOAD_DIR`. Путь можно изменить в `.env`, например: `YABOOK_DOWNLOAD_DIR=MyBooks`.
При этом загружаемые книги загружаются в подпапки по имени автора (Фамилия Имя), внутри которых создаются подпапки по сериям, книги без серий загружаются в корневую папку автора.
Аудиокниги загружаются в единый файл с именем аудиокниги и расширением M4B, в котором в метаданных указаны название аудиокниги, автор, чтец, год, а также разметка на главы.