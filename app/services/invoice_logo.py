"""The business's logo on its invoice PDFs.

`logo_url` of the invoice template (PUT /invoices/templates) is the address POST /api/v1/uploads/ returned: `/api/v1/uploads/{folder}/{filename}`
(a full address on this site works too). The PDF reads that file straight from the platform's upload folder. It never fetches an address over
the network, so a template cannot make the server call an arbitrary URL: a logo hosted elsewhere is not drawn (`logo_status:
external_url_not_rendered`). Upload it with POST /uploads/ and save the returned url instead.

The image is decoded with Pillow (so the file must really be a PNG, JPEG, GIF, BMP or WebP; SVG is not supported), limited in size and pixels,
scaled down, and drawn at the top left of the invoice. A problem with the logo never stops an invoice from being produced: the PDF is made
without it and `logo_status` says why.
"""
from __future__ import annotations

import io
import logging
import re

from fastapi import HTTPException

logger = logging.getLogger(__name__)

UPLOAD_PATH = re.compile(r"^(?:https?://[^/\s]+)?/api/v1/uploads/([^/?#\s]+)/([^/?#\s]+?)(?:[?#].*)?$")
MAX_BYTES = 3 * 1024 * 1024
MAX_SIDE = 4000                      # pixels: a bigger image is refused before it is decoded into memory
DRAW_SIDE = (600, 240)               # the stored picture is reduced to this box: a small PDF and a sharp logo at 20 mm
STATUSES = ("none", "ok", "external_url_not_rendered", "file_not_found", "unsupported_format", "too_large")


def load(logo_url: str | None) -> tuple[bytes | None, str]:
    """(PNG bytes ready to draw, status). Never raises."""
    if not logo_url or not str(logo_url).strip():
        return None, "none"
    match = UPLOAD_PATH.match(str(logo_url).strip())
    if match is None:
        return None, "external_url_not_rendered"
    try:
        from app.services.generic_upload_service import resolve_generic_upload_path

        path = resolve_generic_upload_path(match.group(1), match.group(2))
    except HTTPException:
        return None, "file_not_found"
    except Exception:
        logger.exception("could not resolve the invoice logo %s", logo_url)
        return None, "file_not_found"
    try:
        if path.stat().st_size > MAX_BYTES:
            return None, "too_large"
        from PIL import Image, UnidentifiedImageError

        try:
            with Image.open(path) as image:
                if max(image.size) > MAX_SIDE:
                    return None, "too_large"
                image.load()
                picture = image.convert("RGBA")
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
            return None, "unsupported_format"
        picture.thumbnail(DRAW_SIDE)
        out = io.BytesIO()
        picture.save(out, format="PNG")
        return out.getvalue(), "ok"
    except Exception:
        logger.exception("could not read the invoice logo %s", logo_url)
        return None, "unsupported_format"
