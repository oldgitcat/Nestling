"""Small request-security helpers for the unauthenticated local UI."""

from urllib.parse import urlsplit

from starlette.requests import Request


def is_cross_site_request(request: Request) -> bool:
    """Reject browser mutations that did not originate from this UI.

    Requests without browser metadata (curl, scripts) keep working. A present
    Origin must match the Host header, and Fetch Metadata must be same-origin
    or a direct navigation. This protects the unauthenticated localhost UI from
    form-based cross-site requests without introducing a session store.
    """
    fetch_site = request.headers.get("sec-fetch-site", "").lower()
    if fetch_site and fetch_site not in {"same-origin", "none"}:
        return True
    origin = request.headers.get("origin")
    if not origin:
        return False
    host = request.headers.get("host", "").lower()
    try:
        origin_host = urlsplit(origin).netloc.lower()
    except ValueError:
        return True
    return not host or origin_host != host
