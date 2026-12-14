FROM python:3.14-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --upgrade --no-cache-dir pip \
    && python -m pip install --no-cache-dir setuptools>=78.1.1 wheel \
    && python -m pip install --no-cache-dir -r requirements.txt \
    && python -m pip uninstall -y wheel

COPY main.py .
COPY src ./src

ENV YABOOK_JSON_EVENTS=1
ENV PYTHONUNBUFFERED=1

ENTRYPOINT ["python", "main.py"]
