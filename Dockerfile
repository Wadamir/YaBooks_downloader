FROM python:3.11-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir \
    "httpx[http2]>=0.24.0,<1.0.0" \
    "aiofiles>=23.0.0" \
    "tenacity>=8.0.0" \
    "rich>=13.0.0" \
    "ebooklib>=0.18.0" \
    "lxml>=4.9.0" \
    "beautifulsoup4>=4.12.0"

COPY . .

ENV YABOOK_JSON_EVENTS=1
ENV PYTHONUNBUFFERED=1

ENTRYPOINT ["python", "YaBooks_downloader.py"]
