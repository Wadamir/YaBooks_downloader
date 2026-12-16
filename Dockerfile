FROM python:3.14-slim-trixie

RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends ca-certificates ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1000 app \
    && useradd --uid 1000 --gid app --create-home app

WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --upgrade --no-cache-dir pip \
    && python -m pip install --no-cache-dir setuptools>=78.1.1 wheel \
    && python -m pip install --no-cache-dir -r requirements.txt \
    && python -m pip uninstall -y wheel

COPY --chown=app:app main.py server.py ./
COPY --chown=app:app src ./src
RUN mkdir -p /app/MyBooks /app/data && chown app:app /app/MyBooks /app/data

ENV YABOOK_JSON_EVENTS=1
ENV PYTHONUNBUFFERED=1

USER app

# Start the API server by default
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000"]
