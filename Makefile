# Define default shell environment
SHELL := /bin/bash
VENV := .venv
PYTHON := $(VENV)/bin/python

# Configuration variables
SERVICE_NAME := yabooks
CONTAINER_NAME := yabooks-worker
API_PORT ?= 8000

.PHONY: help up down restart status logs clean full-reset api-check cli setup install auth

# Display available automation commands by default
help:
	@echo "Available automation commands for YaBooks_downloader:"
	@echo "  make up         - Build and start worker container in background mode"
	@echo "  make down       - Stop and remove running container and networks"
	@echo "  make restart    - Restart container to apply new .env settings (without rebuild)"
	@echo "  make status     - Show actual status of the worker container"
	@echo "  make logs       - Follow latest container runtime output streams"
	@echo "  make api-check  - Check if FastAPI server is responding locally"
	@echo "  make clean      - Safely remove unused Docker build cache and dangling images"
	@echo "  make full-reset - Pull latest changes via git and rebuild image with --no-cache"
	@echo "  make setup      - Create a local .venv and install dependencies"
	@echo "  make install    - Install dependencies into the local .venv"
	@echo "  make auth       - Run interactive Yandex authorization"

auth:
	@test -x $(PYTHON) || (echo "Run 'make setup' first" && exit 1)
	$(PYTHON) main.py --auth

setup:
	python3 -m venv $(VENV)
	$(PYTHON) -m pip install --upgrade pip
	$(PYTHON) -m pip install -r requirements.txt

install:
	@test -x $(PYTHON) || $(MAKE) setup
	$(PYTHON) -m pip install -r requirements.txt

# Build image and launch container infrastructure
up:
	docker compose up -d --build

# Bring down running container environment and clear orphan containers
down:
	docker compose down --remove-orphans

# Recreate container to quickly apply updated .env variables without rebuilding image
restart:
	docker compose up -d --force-recreate

# Inspect current runtime status metrics of infrastructure containers
status:
	docker compose ps

# Follow container console log output streams live
logs:
	docker compose logs -f $(SERVICE_NAME) --tail 50

# Quick healthcheck of the local FastAPI endpoint
api-check:
	@curl -s -o /dev/null -w "HTTP Status: %{http_code}\n" http://127.0.0.1:$(API_PORT)/docs || echo "API is unreachable on port $(API_PORT)"

# Run one-off CLI command inside container (Usage: make cli ARGS="--help")
cli:
	docker compose run --rm $(SERVICE_NAME) python main.py $(ARGS)

# Prune unused docker build cache and dangling images to avoid disk exhaustion
clean:
	@echo "Pruning unused build layers and dangling images..."
	docker builder prune -f
	docker image prune -f

# Complete pipeline: fetch repository changes and re-compile application layers cleanly
full-reset: clean
	@echo "Starting full repository update and environment rebuild workflow..."
	git pull --rebase
	docker compose down --remove-orphans
	docker compose build --no-cache
	docker compose up -d
	@echo "Forced clean pipeline full-reset execution completed successfully."
