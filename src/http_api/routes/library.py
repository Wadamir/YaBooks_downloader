"""Library browsing and download endpoints."""

import asyncio
import mimetypes
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from src.config import MYBOOKS_DIR
from src.storage.backends import create_storage_backend

router = APIRouter(prefix="/library", tags=["library"])


@router.get("")
async def list_library(
    request: Request, limit: int = 50, offset: int = 0
) -> dict[str, Any]:
    if limit < 1 or limit > 200 or offset < 0:
        raise HTTPException(status_code=422, detail="Invalid pagination parameters")
    result = await request.app.state.library_registry.list_items(
        limit=limit, offset=offset
    )
    for item in result["items"]:
        item.pop("object_key", None)
        item.pop("file_path", None)
    return result


@router.get("/{object_id}/link")
async def get_library_download_link(
    object_id: str, request: Request
) -> dict[str, Any]:
    registry = request.app.state.library_registry
    item = await registry.get_item(object_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Library item not found")
    backend = create_storage_backend(item["storage_backend"])
    local_download_url = None
    if backend.uses_local_download_route:
        local_download_url = str(
            request.url_for("download_library_file", object_id=object_id)
        )
    try:
        download_url = await asyncio.to_thread(
            backend.create_download_url,
            item,
            local_download_url=local_download_url,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502, detail="Could not create library download link"
        ) from exc
    return {
        "object_id": item["object_id"],
        "storage_backend": item["storage_backend"],
        "object_key": item["object_key"],
        "download_url": download_url,
        "url_expires_in": backend.url_expires_in,
    }


@router.get("/{object_id}/download", name="download_library_file")
async def download_library_file(object_id: str, request: Request) -> FileResponse:
    registry = request.app.state.library_registry
    item = await registry.get_item(object_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Local library item not found")
    backend = create_storage_backend(item["storage_backend"])
    file_path = backend.local_file_path(item)
    if file_path is None:
        raise HTTPException(status_code=404, detail="Local library item not found")
    try:
        resolved_file = file_path.resolve(strict=True)
        resolved_file.relative_to(MYBOOKS_DIR.resolve())
    except (OSError, ValueError):
        await registry.prune_missing_local_files()
        raise HTTPException(status_code=404, detail="Local library file not found")
    media_type = mimetypes.guess_type(resolved_file.name)[0]
    return FileResponse(
        resolved_file,
        media_type=media_type or "application/octet-stream",
        filename=resolved_file.name,
    )
