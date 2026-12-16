"""Storage backend for finished downloads."""

import hashlib
import mimetypes
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.config import (
    MYBOOKS_DIR,
    S3_ACCESS_KEY,
    S3_BUCKET,
    S3_ENDPOINT_URL,
    S3_PRESIGNED_URL_TTL,
    S3_PREFIX,
    S3_REGION,
    S3_SECRET_KEY,
    TASK_DB_PATH,
    validate_storage_config,
)
from src.services.library_registry import LibraryRegistry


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
    download_url = client.generate_presigned_url(
        "get_object",
        Params={"Bucket": S3_BUCKET, "Key": object_key},
        ExpiresIn=S3_PRESIGNED_URL_TTL,
        HttpMethod="GET",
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
    }
    LibraryRegistry(TASK_DB_PATH).register_sync(
        {"storage_backend": "s3", "file_path": None, **item}
    )
    return {
        "storage_backend": "s3",
        **item,
        "download_url": download_url,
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
    }
    LibraryRegistry(TASK_DB_PATH).register_sync(item)
    return item


def create_download_url(object_key: str) -> str:
    """Sign a fresh GET URL locally for a registered S3 object."""
    validate_storage_config()
    return create_s3_client().generate_presigned_url(
        "get_object",
        Params={"Bucket": S3_BUCKET, "Key": object_key},
        ExpiresIn=S3_PRESIGNED_URL_TTL,
        HttpMethod="GET",
    )
