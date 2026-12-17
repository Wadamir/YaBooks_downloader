# Yandex Books downloader

**Language:** [English](README.md) | **Russian**

## Быстрый старт

Рекомендуемый Docker-запуск управляется через `make`:

```bash
make setup
make auth
make up
```

`make setup` создаст локальное окружение `.venv` и установит зависимости.
`make auth` откроет Yandex OAuth и сохранит токен как `YABOOK_AUTH_TOKEN` в
`.env` с правами только для владельца (`0600`).
`make up` соберёт Docker-образ и запустит API-сервис.

Скачать ресурс можно через одноразовый CLI-контейнер:

```bash
make cli ARGS="--min_bitrate https://books.yandex.ru/audiobooks/UUID"
```

Пример:

```bash
make cli ARGS="https://books.yandex.ru/books/dvorets-iz-zolota-i-slez-Poa4BeRq"
```

В zsh ссылки с `?` или `&` необходимо заключать в кавычки:

```bash
docker compose run --rm yabooks python main.py --json-events --min_bitrate \
  "https://books.yandex.ru/audiobooks/dyhanie-C4duQT3G?utm_place=post_sliderD"
```

Скачанные файлы появятся в папке [MyBooks](MyBooks).

Полезные команды Docker:

```bash
make restart   # Применить обновленные значения из .env
make status    # Показать статус контейнера
make logs      # Следить за логами контейнера
make down      # Остановить и удалить контейнер
```

## JSON progress events

Используйте `--json-events` или `YABOOK_JSON_EVENTS=1` для
машиночитаемого протокола с одним JSON-объектом в каждой строке. В этом режиме
stdout содержит только JSON: текст Rich-консоли, предупреждения, ошибки и логи
приложения преобразуются в JSON-события.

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

Пример событий:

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

### Справочник JSON-событий

| Событие | Статус / поля | Назначение |
|---|---|---|
| `progress` | `stage=reading_info` | Чтение метаданных ресурса |
| `progress` | `stage=downloading_chapters`, `done`, `total` | Прогресс скачивания глав |
| `progress` | `stage=merging_audiobook` | Начало объединения FFmpeg |
| `storage_uploading` | `storage_backend=s3` | Готовый файл выгружается в S3 |
| `progress` | `stage=downloading`, `done`, `total` | Прогресс скачивания для книг и комиксов |
| `progress` | `stage=merging` | Общая стадия объединения для неаудиокниг |
| `console` | `level=info\|warning\|error`, `message` | Текст консоли в JSON-протоколе |
| HTTP/application log | `timestamp`, `level`, `logger`, `message` | Строка стандартного логгера |
| `download_lifecycle` | `kind=page`, `status=start\|finish`, `page`, `url` | Жизненный цикл скачивания страницы API |
| `download_lifecycle` | `kind=chapter`, `status=start\|finish`, `number`, `chapter`, `success`, `bytes` | Жизненный цикл скачивания главы |
| `download_lifecycle` | `kind=merge`, `status=start\|finish`, `chapters`, `success`, `file_path`, `size_bytes` | Жизненный цикл объединения M4B |
| `download_lifecycle` | `kind=audiobook`, `status=finish`, `success`, `title`, `file_path`, `size_bytes`, `message` | Итоговое состояние аудиокниги |
| `chapter_started` | `number`, `chapter` | Начата последовательность попыток скачивания главы |
| `chapter_retry` | `number`, `chapter`, `attempt`, `error` | Начата повторная попытка скачивания главы |
| `chapter_completed` | `number`, `chapter`, `bytes` | Глава успешно скачана |
| `chapter_failed` | `number`, `chapter` | Глава не скачалась после всех попыток |
| `chapter_speed` | `number`, `chapter`, поля скорости скачивания | Статистика передачи главы |
| `merge_started` | `chapters` | Начато объединение FFmpeg |
| `merge_progress` | `phase`, прошедшее время, размер файла и позиция/процент FFmpeg, если доступны | Heartbeat объединения каждые 10 секунд |
| `merge_completed` | `file_path`, `size_bytes` | Объединение FFmpeg завершено |
| `completed` | `file_path`, `download_url`, `object_key`, `size_bytes` | Скачивание и сохранение завершены |
| `failed` | `error` | Скачивание завершилось ошибкой |

Для каждой главы и страницы API отправляются два JSON-события жизненного
цикла: `status=start`, затем `status=finish`. Объединение M4B также
использует пару `start`/`finish`. В finish-событии есть `success=true` или
`success=false`; при ошибке дополнительно передается поле `error`.
При подготовке глав `ffprobe` запускается максимум для двух файлов одновременно;
если длительность известна из API, повторный запуск `ffprobe` не нужен.

Docker Compose (после авторизации):

```bash
docker compose build
docker compose run --rm yabooks python main.py --json-events --min_bitrate \
  "https://books.yandex.ru/audiobooks/UUID"
```

Для интерактивной авторизации запустите:

```bash
make setup
make auth
```

FFmpeg and ffprobe are installed inside the image. The download folder is
mounted at `YaBooks_downloader/MyBooks`.

## API-сервис

Docker Compose запускает FastAPI по адресу `http://127.0.0.1:8000`. Порт
хоста можно изменить параметром `YABOOK_API_PORT` в `.env`.
Чтобы автоматически удалять файлы из `MyBooks`, задайте
`YABOOK_FILE_RETENTION_DAYS` больше нуля. Удаляются файлы, время изменения
которых старше указанного числа дней. В CLI очистка выполняется при каждом
запуске; API очищает при старте и затем раз в сутки. Значение `0` по умолчанию
отключает удаление.
Эта настройка удаляет только локальные файлы; срок хранения объектов в S3
задаётся lifecycle-политикой бакета. В режиме S3 локальный итоговый файл
удаляется сразу после успешной выгрузки.
Для выгрузки готовых файлов в S3 задайте `YABOOK_STORAGE_BACKEND=s3` и
заполните endpoint, bucket, access key и secret key в `.env`. Скачивание,
создание EPUB/CBZ и объединение аудиокниг остаются локальными; после успешной
выгрузки локальный итоговый файл удаляется. Для Beget используются регион
`ru1` и endpoint `https://s3.ru1.storage.beget.cloud`. Для обоих backend API
возвращает постоянную ссылку вида
`PUBLIC_SERVER/library/{object_id}/download`. Укажите в `PUBLIC_SERVER`
внешний базовый адрес API, например `https://books.example.com`. В режиме S3
ссылка перенаправляет на временную подписанную ссылку; по умолчанию она
действует 24 часа. Срок задаётся через `YABOOK_S3_PRESIGNED_URL_TTL` в секундах,
максимум — 7 дней. Оставьте бакет приватным и защитите `.env`.
Во время передачи статус API-задачи — `uploading` («выгрузка»); в результате
и событии `completed` будут `download_url` и ключ объекта `object_key`.
При старте в локальном режиме API проверяет доступность хоста и порта
`PUBLIC_SERVER`; loopback-адреса вроде `localhost` пропускаются, так как сервер
ещё не слушает порт во время собственной инициализации. В режиме S3 проверяется
наличие обязательных настроек S3, а `PUBLIC_SERVER` не проверяется.
Все готовые файлы, независимо от локального или S3-хранилища, попадают в общий
SQLite-реестр на постоянном Docker volume. При старте API существующие локальные
EPUB/CBZ/M4B также индексируются. Посмотреть каталог можно через
`GET /library?limit=50&offset=0`; ответ включает файл и структурированные поля
ресурса: авторов, чтецов, жанры, серию и номер, год оригинального издания, тип
ресурса и язык оригинала. Их можно комбинировать как фильтры через параметры
`author`, `narrator`, `genre`, `series`, `original_year`, `content_type` и
`language`; текстовые значения сравниваются без учёта регистра. Запрос
`GET /library/{object_id}/link` возвращает постоянную ссылку `PUBLIC_SERVER`.
S3-файлы остаются в бакете до ручного удаления или применения lifecycle-политики.
В SQLite-файлы хранятся в `library_items`, метаданные ресурсов — в
`library_resources`; авторы и чтецы, жанры и серии вынесены в справочники и
связи с ресурсами. Полный набор извлечённых метаданных сохраняется в
`library_resources.metadata_json`. Старые записи автоматически не заполняются
новыми структурированными данными.
Задачи и события прогресса хранятся в постоянном Docker volume
`yabooks_data` и сохраняются при пересоздании контейнера. Поставленные в
очередь задачи продолжат выполняться после запуска; прерванные во время
загрузки будут отмечены как failed — их нужно отправить повторно. Команда
`docker compose down -v` удаляет эту историю.

Для `lang` поддерживаются `ru` и `en`. При неподдерживаемом значении API
использует допустимое значение `YABOOK_LANG`, а если оно тоже неверно — `en`.

### Общая Docker-сеть для внешних клиентов

API загрузчика можно использовать из других контейнеров, например из
Telegram-бота. Для этого контейнеры должны находиться в одной Docker-сети.

Сервис `yabooks` подключен к сети `yabooks-net`. Docker Compose загрузчика
создаёт эту сеть автоматически при запуске:

```yaml
services:
  yabooks:
    # остальная конфигурация
    networks:
      - yabooks-net
    ports:
      - "127.0.0.1:${YABOOK_API_PORT:-8000}:8000"

networks:
  yabooks-net:
    name: yabooks-net
```

В compose другого проекта объявите ту же сеть как внешнюю:

```yaml
services:
  bot:
    # остальная конфигурация
    networks:
      - yabooks-net
    environment:
      YABOOK_API_URL: http://yabooks:8000

networks:
  yabooks-net:
    external: true
    name: yabooks-net
```

Сначала запустите compose загрузчика, чтобы он создал сеть, затем — compose
клиента. Из контейнеров API доступен по адресу `http://yabooks:8000`, где
`yabooks` — имя сервиса в compose загрузчика. Имя контейнера `yabooks-worker` и
адрес `localhost` для связи между контейнерами использовать не нужно.

Публикация порта `127.0.0.1:${YABOOK_API_PORT:-8000}:8000` предназначена для
доступа с самого сервера и не участвует в соединении контейнеров через общую
сеть. Изменение порта хоста не меняет внутренний адрес `http://yabooks:8000`.

Compose загрузчика создаёт сеть при запуске; отдельная команда для её создания
не требуется. Не удаляйте сеть, пока ей пользуются другие compose-проекты.

Создать задачу загрузки:

```bash
curl -X POST http://127.0.0.1:8000/tasks \
  -H "Content-Type: application/json" \
  -d '{"url":"https://books.yandex.ru/books/UUID","lang":"ru","min_bitrate":false,"max_bitrate":false}'
```

Ответ содержит `task_id`. Статус и события можно проверить так:

```bash
curl http://127.0.0.1:8000/tasks/TASK_ID
curl -N http://127.0.0.1:8000/tasks/TASK_ID/events
curl 'http://127.0.0.1:8000/library?limit=50&offset=0'
curl http://127.0.0.1:8000/library/OBJECT_ID/link
```

Интерактивная документация API доступна по адресу
`http://127.0.0.1:8000/docs`.

Дополнительные параметры в `.env` имеют те же значения по умолчанию:

```env
YABOOK_MAX_CONCURRENT_DOWNLOADS=3
YABOOK_MAX_CONCURRENT_FFPROBES=2
YABOOK_DOWNLOAD_RETRY_ATTEMPTS=3
YABOOK_DOWNLOAD_RETRY_DELAY=2
YABOOK_TITLE_MAX_LENGTH=60
YABOOK_LANG=en
YABOOK_JSON_EVENTS=1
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
`YABOOK_MAX_CONCURRENT_FFPROBES` задаёт число одновременных проверок длительности
глав, если API не предоставило эти данные. По умолчанию — `2`; допустимые значения
от `1` до `8`.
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
  *--metadata-format json|text*&ensp;&ensp;&ensp;Формат метаданных (`json` используется по умолчанию)
  *--json-events*&ensp;&ensp;&ensp;Вывод прогресса в формате JSON

Примеры режима получения метаданных:

```bash
python main.py --metadata-only https://books.yandex.ru/books/UUID
docker compose run --rm yabooks python main.py --metadata-only \
  "https://books.yandex.ru/books/UUID"
```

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
Для доступа к книгам требуется токен. Команда `make auth` сохраняет его в
`.env` как `YABOOK_AUTH_TOKEN`. Файл создаётся с правами только для владельца
(`0600`) и исключён из Git и контекста сборки Docker. Также можно задать
`YABOOK_AUTH_TOKEN` в окружении приложения.

Файл `token.txt` больше не используется: если у вас осталась старая копия,
удалите её.

![Авторизация](https://github.com/kettle017/RU_Bookmate_downloader/assets/37309120/bb3453eb-5d44-4410-b2e1-05193c88333e)

## Скачанные книги
Скачанные в процессе работы книги загружаются в папку `MyBooks`, указанную по умолчанию в переменной `YABOOK_DOWNLOAD_DIR`. Путь можно изменить в `.env`, например: `YABOOK_DOWNLOAD_DIR=MyBooks`.
При этом загружаемые книги загружаются в подпапки по имени автора (Фамилия Имя), внутри которых создаются подпапки по сериям, книги без серий загружаются в корневую папку автора.
Аудиокниги загружаются в единый файл с именем аудиокниги и расширением M4B, в котором в метаданных указаны название аудиокниги, автор, чтец, год, а также разметка на главы.
