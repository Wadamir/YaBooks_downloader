"""Library browsing and download endpoints."""

import asyncio
import mimetypes
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse

from src.config import MYBOOKS_DIR
from src.storage.backends import create_storage_backend

router = APIRouter(prefix="/library", tags=["library"])


@router.get("")
async def list_library(
    request: Request,
    limit: int = 50,
    offset: int = 0,
    author: str | None = None,
    genre: str | None = None,
    original_year: int | None = None,
    content_type: str | None = None,
    language: str | None = None,
    series: str | None = None,
    narrator: str | None = None,
) -> dict[str, Any]:
    if limit < 1 or limit > 200 or offset < 0:
        raise HTTPException(status_code=422, detail="Invalid pagination parameters")
    result = await request.app.state.library_registry.list_items(
        limit=limit,
        offset=offset,
        author=author,
        genre=genre,
        original_year=original_year,
        content_type=content_type,
        language=language,
        series=series,
        narrator=narrator,
    )
    for item in result["items"]:
        item.pop("object_key", None)
        item.pop("file_path", None)
    return result


@router.delete("/{object_id}")
async def delete_library_item(object_id: str, request: Request) -> dict[str, Any]:
    registry = request.app.state.library_registry
    item = await registry.get_item(object_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Library item not found")

    backend = create_storage_backend(item["storage_backend"])
    try:
        await asyncio.to_thread(backend.delete_stored_item, item)
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Could not delete the library item",
        ) from exc

    deleted = await registry.delete_item(object_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Library item not found")
    return {"object_id": object_id, "deleted": True}


@router.get("/{object_id}/link")
async def get_library_download_link(
    object_id: str, request: Request
) -> dict[str, Any]:
    registry = request.app.state.library_registry
    item = await registry.get_item(object_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Library item not found")
    backend = create_storage_backend(item["storage_backend"])
    try:
        download_url = await asyncio.to_thread(
            backend.create_download_url,
            item,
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


@router.get(
    "/{object_id}/download", name="download_library_file", response_model=None
)
async def download_library_file(
    object_id: str, request: Request
) -> FileResponse | RedirectResponse:
    registry = request.app.state.library_registry
    item = await registry.get_item(object_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Library item not found")
    backend = create_storage_backend(item["storage_backend"])
    if item["storage_backend"] == "s3":
        try:
            download_url = await asyncio.to_thread(backend.create_download_url, item)
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail="Could not create library download link"
            ) from exc
        return RedirectResponse(download_url, status_code=307)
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
