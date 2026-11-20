"""Pure input validation and naming helpers (no I/O, easy to test)."""

import re
from pathlib import Path
from urllib.parse import quote

_UNSAFE_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def safe_display_name(name: str) -> str:
    """Original names are metadata only: drop directories and control chars."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = Path(base).name
    base = _UNSAFE_CHARS.sub("_", base).strip() or "upload"
    return base[:255]


def content_disposition(name: str) -> str:
    """RFC 5987 value: quoted ASCII fallback plus the UTF-8 form."""
    base = safe_display_name(name)
    fallback = re.sub(r'[^A-Za-z0-9._ -]', "_", base).replace('"', "_") or "upload"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(base, safe='')}"


def runner_input_name(artifact: dict) -> str:
    """Deterministic, safe file name inside the sandbox.

    The original name stays in PostgreSQL only; the sandbox sees an ASCII
    name with a short artifact prefix so replays resolve the same path.
    """
    original = artifact["original_name"]
    suffix = ""
    if "." in original:
        candidate = original.rsplit(".", 1)[1]
        if candidate.isalnum() and len(candidate) <= 12:
            suffix = "." + candidate.lower()
    return f"input-{str(artifact['id'])[:8]}{suffix}"
