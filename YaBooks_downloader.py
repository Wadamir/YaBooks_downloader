#!/usr/bin/env python3
"""Compatibility entry point for the Yandex Books downloader."""

from main import run
import asyncio


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
