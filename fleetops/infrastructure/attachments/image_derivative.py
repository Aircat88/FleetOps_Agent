"""Auditable image derivative preparation for provider size limits."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io


class ImagePreparationError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class ImageDerivative:
    derivative_id: str
    data: bytes
    media_type: str
    input_sha256: str
    output_sha256: str
    width: int
    height: int
    quality: int | None
    handler_id: str = "fleetops.image"
    handler_version: str = "1"


def make_image_derivative(
    raw: bytes,
    *,
    media_type: str,
    max_bytes: int,
    max_dimension: int = 4096,
) -> ImageDerivative:
    """Resize/re-encode only when explicitly requested by a provider budget."""
    if len(raw) <= max_bytes:
        digest = hashlib.sha256(raw).hexdigest()
        return ImageDerivative(
            derivative_id=f"der_{digest[:24]}", data=raw, media_type=media_type,
            input_sha256=digest, output_sha256=digest, width=0, height=0, quality=None,
        )
    try:
        from PIL import Image
    except ImportError as exc:
        raise ImagePreparationError("preparation_dependency_missing") from exc
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
    except Exception as exc:
        raise ImagePreparationError("image_decode_failed") from exc
    image.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
    candidates: list[tuple[bytes, str, int | None]] = []
    for fmt, mime, quality in (("JPEG", "image/jpeg", 90), ("PNG", "image/png", None)):
        out = io.BytesIO()
        try:
            value = image.convert("RGB") if fmt == "JPEG" else image
            kwargs = {"quality": quality, "optimize": True} if quality else {"optimize": True}
            value.save(out, format=fmt, **kwargs)
        except Exception:
            continue
        candidates.append((out.getvalue(), mime, quality))
    valid = [item for item in candidates if len(item[0]) <= max_bytes]
    if not valid:
        raise ImagePreparationError("image_budget_exceeded")
    data, mime, quality = min(valid, key=lambda item: len(item[0]))
    input_sha = hashlib.sha256(raw).hexdigest()
    output_sha = hashlib.sha256(data).hexdigest()
    return ImageDerivative(
        derivative_id=f"der_{output_sha[:24]}", data=data, media_type=mime,
        input_sha256=input_sha, output_sha256=output_sha,
        width=image.width, height=image.height, quality=quality,
    )

