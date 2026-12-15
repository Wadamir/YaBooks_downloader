FROM python:3.14-slim-trixie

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

COPY main.py server.py ./
COPY src ./src

ENV YABOOK_JSON_EVENTS=1
ENV PYTHONUNBUFFERED=1

# Start the API server by default
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000"]
