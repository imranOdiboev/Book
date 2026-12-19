"""Book covers live outside the static directory, both locally and on Object Storage."""

import re
from contextlib import closing, contextmanager
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from flask import current_app
from PIL import Image, ImageOps
from werkzeug.datastructures import FileStorage

MAX_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 20_000_000
MAX_SIZE = (1200, 1800)


class CoverError(ValueError):
    """A message that can safely be displayed to the user."""


def _webp(upload: FileStorage) -> bytes:
    data = upload.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise CoverError("Размер обложки не должен превышать 5 МБ.")
    try:
        # Inspect the actual file, irrespective of its name and declared MIME type.
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height > MAX_PIXELS:
                raise CoverError(
                    "Разрешение обложки не должно превышать 20 мегапикселей."
                )
            if getattr(image, "is_animated", False):
                raise CoverError("Выберите обложку без анимации.")
            ImageOps.exif_transpose(image, in_place=True)
            image.thumbnail(MAX_SIZE, Image.Resampling.LANCZOS)
            # Re-encode the pixels only, without retaining private EXIF or other metadata.
            clean = image.convert("RGBA" if image.has_transparency_data else "RGB")
            clean.info.clear()
            result = BytesIO()
            clean.save(result, format="WEBP", quality=86)
            return result.getvalue()
    except CoverError:
        raise
    except (
        OSError,
        ValueError,
        SyntaxError,
        EOFError,
        Image.DecompressionBombError,
    ) as exc:
        raise CoverError(
            "Выберите исправное изображение в формате JPEG, PNG или WebP."
        ) from exc


def _s3_client():
    if "covers_s3" not in current_app.extensions:
        cfg = current_app.config
        if not all(cfg.get(k) for k in ("S3_BUCKET", "S3_ACCESS_KEY", "S3_SECRET_KEY")):
            raise CoverError("Хранилище обложек не настроено.")
        current_app.extensions["covers_s3"] = boto3.session.Session().client(
            "s3",
            endpoint_url=cfg.get("S3_ENDPOINT_URL")
            or "https://storage.yandexcloud.net",
            region_name=cfg.get("S3_REGION") or "ru-central1",
            aws_access_key_id=cfg["S3_ACCESS_KEY"],
            aws_secret_access_key=cfg["S3_SECRET_KEY"],
            config=Config(
                signature_version="s3v4",
                connect_timeout=2,
                read_timeout=5,
                retries={"total_max_attempts": 2, "mode": "standard"},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
                s3={"addressing_style": "path"},
            ),
        )
    return current_app.extensions["covers_s3"]


@contextmanager
def _storage(key: str):
    if not re.fullmatch(r"[a-f0-9]{32}\.webp", key):
        raise CoverError("Некорректный ключ обложки.")
    cfg = current_app.config
    try:
        if cfg["STORAGE_BACKEND"] == "s3":
            yield _s3_client(), {"Bucket": cfg["S3_BUCKET"], "Key": key}
        elif cfg["STORAGE_BACKEND"] == "local":
            yield None, Path(cfg["COVER_DIR"]) / key
        else:
            raise CoverError("Хранилище обложек не настроено.")
    except (OSError, BotoCoreError, ClientError) as exc:
        current_app.logger.warning("Cover storage error: %s", type(exc).__name__)
        raise CoverError("Хранилище обложек временно недоступно.") from exc


def save_cover(file_storage: FileStorage) -> str:
    data = _webp(file_storage)
    key = f"{uuid4().hex}.webp"
    with _storage(key) as (client, target):
        if client is None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        else:
            client.put_object(**target, Body=data, ContentType="image/webp")
    return key


def open_cover(key: str) -> bytes:
    with _storage(key) as (client, target):
        if client is None:
            return target.read_bytes()
        with closing(client.get_object(**target)["Body"]) as body:
            return body.read()


def delete_cover(key: str) -> None:
    with _storage(key) as (client, target):
        if client is None:
            target.unlink(missing_ok=True)
        else:
            client.delete_object(**target)
