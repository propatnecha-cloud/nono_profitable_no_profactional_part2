"""Pure URL helpers used by the listing-discovery regression tests."""
import re
from urllib.parse import urljoin, urlparse

VIDEO_PATH = re.compile(r"^/(?:[a-z]{2}(?:-[a-z]{2})?/)?video/[^/?#]+/?$", re.I)
ALLOWED_HOSTS = {"www.superporn.com", "superporn.com"}


def canonical_video_url(href: str, base_url: str) -> str | None:
    """Return a canonical video-page URL, including optional locale prefixes."""
    absolute = urljoin(base_url, href or "")
    parsed = urlparse(absolute)
    if parsed.scheme not in {"http", "https"}:
        return None
    if (parsed.hostname or "").lower() not in ALLOWED_HOSTS:
        return None
    if not VIDEO_PATH.fullmatch(parsed.path):
        return None
    return f"https://www.superporn.com{parsed.path.rstrip('/')}"
