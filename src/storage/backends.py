"""Storage backend for finished downloads."""

import hashlib
import mimetypes
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from src.config import (
    MYBOOKS_DIR,
    PUBLIC_SERVER,
    S3_ACCESS_KEY,
    S3_BUCKET,
    S3_ENDPOINT_URL,
    S3_PRESIGNED_URL_TTL,
    S3_PREFIX,
    S3_REGION,
    S3_SECRET_KEY,
    STORAGE_BACKEND,
    TASK_DB_PATH,
    validate_storage_config,
)
from src.db.library_registry import LibraryRegistry


class StorageBackend(Protocol):
    name: str
    has_upload_stage: bool
    uses_local_download_route: bool
    removes_local_file_after_store: bool
    url_expires_in: int | None

    def store_completed_file(
        self,
        file_path: Path,
        *,
        title: str,
        author: str | None,
        resource_uuid: str,
        content_type: str,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...

    def create_download_url(
        self, item: dict[str, Any], *, local_download_url: str | None = None
    ) -> str: ...

    def local_file_path(self, item: dict[str, Any]) -> Path | None: ...

    def delete_stored_item(self, item: dict[str, Any]) -> None: ...


class LocalStorageBackend:
    name = "local"
    has_upload_stage = False
    uses_local_download_route = True
    removes_local_file_after_store = False
    url_expires_in = None

    def store_completed_file(self, file_path: Path, **metadata: Any) -> dict[str, Any]:
        return register_local_file(file_path, **metadata)

    def create_download_url(
        self, item: dict[str, Any], *, local_download_url: str | None = None
    ) -> str:
        return public_download_url(item["object_id"])

    def local_file_path(self, item: dict[str, Any]) -> Path | None:
        if item.get("storage_backend") != self.name or not item.get("file_path"):
            return None
        return Path(item["file_path"])

    def delete_stored_item(self, item: dict[str, Any]) -> None:
        file_path = self.local_file_path(item)
        if file_path is None:
            raise ValueError("Local library item has no file path")
        resolved_file = file_path.resolve(strict=False)
        try:
            resolved_file.relative_to(MYBOOKS_DIR.resolve())
        except ValueError as exc:
            raise ValueError("Library file is outside the configured download directory") from exc
        if resolved_file.is_file() or resolved_file.is_symlink():
            resolved_file.unlink()


class S3StorageBackend:
    name = "s3"
    has_upload_stage = True
    uses_local_download_route = False
    removes_local_file_after_store = True
    url_expires_in = S3_PRESIGNED_URL_TTL

    def store_completed_file(self, file_path: Path, **metadata: Any) -> dict[str, Any]:
        return upload_completed_file(file_path, **metadata)

    def create_download_url(
        self, item: dict[str, Any], *, local_download_url: str | None = None
    ) -> str:
        if not item.get("object_key"):
            raise ValueError("S3 library item has no object key")
        return create_s3_download_url(item["object_key"])

    def local_file_path(self, item: dict[str, Any]) -> Path | None:
        return None

    def delete_stored_item(self, item: dict[str, Any]) -> None:
        if not item.get("object_key"):
            raise ValueError("S3 library item has no object key")
        create_s3_client().delete_object(
            Bucket=S3_BUCKET,
            Key=item["object_key"],
        )


def create_storage_backend(name: str | None = None) -> StorageBackend:
    """Return the configured storage provider or a provider for a catalog item."""
    selected = (name or STORAGE_BACKEND).strip().lower()
    if selected == "local":
        return LocalStorageBackend()
    if selected == "s3":
        return S3StorageBackend()
    raise ValueError(f"Unsupported storage backend: {selected}")


def create_s3_client() -> Any:
    """Create a path-style, Signature V4 client for an S3-compatible endpoint."""
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT_URL,
        region_name=S3_REGION,
        aws_access_key_id=S3_ACCESS_KEY,
        aws_secret_access_key=S3_SECRET_KEY,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
        ),
    )


def upload_completed_file(
    file_path: Path,
    *,
    title: str,
    author: str | None,
    resource_uuid: str,
    content_type: str,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Upload a finished local file and create a private presigned GET URL."""
    validate_storage_config()
    library_root = MYBOOKS_DIR.resolve()
    resolved_file = file_path.resolve(strict=True)
    try:
        relative_path = resolved_file.relative_to(library_root)
    except ValueError as exc:
        raise ValueError("File to upload is outside the configured download directory") from exc

    key_parts = [part for part in (S3_PREFIX, relative_path.as_posix()) if part]
    object_key = "/".join(key_parts)
    mime_type = mimetypes.guess_type(resolved_file.name)[0]
    extra_args = {"ContentType": mime_type} if mime_type else {}

    client = create_s3_client()
    client.upload_file(
        str(resolved_file),
        S3_BUCKET,
        object_key,
        ExtraArgs=extra_args,
    )
    object_id = hashlib.sha256(f"{S3_BUCKET}/{object_key}".encode()).hexdigest()[:32]
    item = {
        "object_id": object_id,
        "object_key": object_key,
        "title": title or resolved_file.stem,
        "author": author,
        "resource_uuid": resource_uuid,
        "content_type": content_type,
        "format": resolved_file.suffix.lower().lstrip("."),
        "size_bytes": resolved_file.stat().st_size,
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
        "metadata": metadata,
    }
    LibraryRegistry(TASK_DB_PATH).register_sync(
        {"storage_backend": "s3", "file_path": None, **item}
    )
    return {
        "storage_backend": "s3",
        **{key: value for key, value in item.items() if key != "metadata"},
        "download_url": create_s3_download_url(object_key),
        "url_expires_in": S3_PRESIGNED_URL_TTL,
        "file_path": None,
    }


def register_local_file(
    file_path: Path,
    *,
    title: str,
    author: str | None,
    resource_uuid: str,
    content_type: str,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Keep the persistent catalog populated when storing files locally."""
    library_root = MYBOOKS_DIR.resolve()
    resolved_file = file_path.resolve(strict=True)
    try:
        resolved_file.relative_to(library_root)
    except ValueError as exc:
        raise ValueError("File to register is outside the configured download directory") from exc

    item = {
        "object_id": hashlib.sha256(f"local:{resolved_file}".encode()).hexdigest()[:32],
        "storage_backend": "local",
        "object_key": None,
        "file_path": str(resolved_file),
        "title": title or resolved_file.stem,
        "author": author,
        "resource_uuid": resource_uuid,
        "content_type": content_type,
        "format": resolved_file.suffix.lower().lstrip("."),
        "size_bytes": resolved_file.stat().st_size,
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
        "metadata": metadata,
    }
    LibraryRegistry(TASK_DB_PATH).register_sync(item)
    item.pop("metadata", None)
    item["download_url"] = public_download_url(item["object_id"])
    return item


def public_download_url(object_id: str) -> str:
    """Build the stable public API URL for a library item."""
    return f"{PUBLIC_SERVER}/library/{object_id}/download"


def create_s3_download_url(object_key: str) -> str:
    """Sign a fresh GET URL locally for a registered S3 object."""
    validate_storage_config()
    return create_s3_client().generate_presigned_url(
        "get_object",
        Params={"Bucket": S3_BUCKET, "Key": object_key},
        ExpiresIn=S3_PRESIGNED_URL_TTL,
        HttpMethod="GET",
    )
