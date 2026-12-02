"""Proof-of-delivery photo handling.

Uploads are decoded and re-encoded as plain JPEG: this removes EXIF data (including GPS location and
camera details), blocks anything that is not really an image, and limits size."""
import io
import secrets

from PIL import Image, ImageOps

from . import config

Image.MAX_IMAGE_PIXELS = 40_000_000  # refuse decompression bombs
ALLOWED = {"JPEG", "PNG", "WEBP"}


class BadImage(ValueError):
    pass


def clean_image(raw: bytes) -> bytes:
    if not raw or len(raw) > config.MAX_PHOTO_BYTES:
        raise BadImage("The photo is empty or larger than 6 MB.")
    try:
        probe = Image.open(io.BytesIO(raw))
        probe.verify()
        im = Image.open(io.BytesIO(raw))
        if im.format not in ALLOWED:
            raise BadImage("Please upload a JPEG, PNG or WebP photo.")
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((1600, 1600))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=82, optimize=True)  # a new file: no metadata is carried over
        return out.getvalue()
    except BadImage:
        raise
    except Exception as exc:  # corrupt files, bombs, unsupported formats
        raise BadImage("That file is not a valid photo.") from exc


def save(data: bytes) -> str:
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    name = secrets.token_hex(16) + ".jpg"
    (config.UPLOAD_DIR / name).write_bytes(data)
    return name


def path(name: str):
    return config.UPLOAD_DIR / name


def remove(name: str) -> None:
    try:
        path(name).unlink()
    except FileNotFoundError:
        pass
