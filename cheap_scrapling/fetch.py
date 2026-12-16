"""Page fetching through Scrapling: http (curl_cffi with browser impersonation) or browser (stealth Chromium)."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Callable, Iterator

from cheap_scrapling.recipes import HTTP_REQUEST_OPTIONS

HTTP_DEFAULTS = {"impersonate": "chrome", "stealthy_headers": True, "timeout": 30, "retries": 2}
BROWSER_DEFAULTS = {"headless": True, "block_ads": True, "timeout": 30000, "max_pages": 1}

Getter = Callable[[str], Any]


@contextmanager
def open_fetcher(fetcher: str, options: dict | None = None) -> Iterator[Getter]:
    """Yields get(url, page_action=None) -> Scrapling Response. One session for all pages: cookies and the browser
    are reused. page_action(page) runs in the browser after the page loads (ignored for http)."""
    options = dict(options or {})
    if fetcher == "http":
        from scrapling.fetchers import FetcherSession

        per_request = {k: options.pop(k) for k in list(options) if k in HTTP_REQUEST_OPTIONS}
        with FetcherSession(**{**HTTP_DEFAULTS, **options}) as session:
            yield lambda url, page_action=None: session.get(url, **per_request)
    elif fetcher == "browser":
        from scrapling.fetchers import StealthySession

        with StealthySession(**{**BROWSER_DEFAULTS, **options}) as session:
            yield lambda url, page_action=None: session.fetch(url, page_action=page_action) if page_action else session.fetch(url)
    else:
        raise ValueError(f"Nieznany fetcher: {fetcher}")


def fetch_one(url: str, fetcher: str = "http", options: dict | None = None, page_action: Callable | None = None) -> Any:
    with open_fetcher(fetcher, options) as get:
        return get(url, page_action)


def status_of(page: Any) -> int:
    return int(getattr(page, "status", 0) or 0)


def blocked_hint(status: int, fetcher: str) -> str:
    if status in (401, 403, 429, 503) and fetcher == "http":
        return " Strona może blokować boty: spróbuj fetcher=\"browser\" (a przy Cloudflare fetch_options {\"solve_cloudflare\": true})."
    if status in (401, 403, 429, 503):
        return " Spróbuj fetch_options {\"solve_cloudflare\": true}, większego delay_s albo proxy."
    return ""
