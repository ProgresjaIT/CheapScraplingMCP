"""MCP server: the AI designs a recipe once, then recipes run without AI and write CSV files."""

from __future__ import annotations

import json
import sys
from typing import Any

import anyio
from mcp.server import MCPServer

from cheap_scrapling.config import Settings
from cheap_scrapling.extract import empty_ratio, next_page_url
from cheap_scrapling.fetch import blocked_hint, fetch_one, open_fetcher, status_of
from cheap_scrapling.recipes import FETCHERS, RecipeError, RecipeStore, _check_url, check_name, parse_recipe
from cheap_scrapling.runner import JobManager
from cheap_scrapling.scrape import NO_LIMIT, scrape_page
from cheap_scrapling.skeleton import page_outline

INSTRUCTIONS = """Cheap scraping: work out selectors once, then scrape without reading pages.
Workflow: find_recipe(url) first. If a recipe fits, run_recipe(name) and poll job_status(job_id).
Otherwise: inspect_page(url) -> write a recipe -> test_recipe(recipe) until rows look right -> save_recipe -> run_recipe.
Data shown only after clicking an item (modal): inspect_page(url, fetcher="browser", click=item, css_selector="[role=dialog]"), then recipe.detail.
Never paste page contents to the user; report the CSV path, row count and warnings.
If a run warns that fields are empty or finds 0 items, the site changed: inspect_page again and fix the recipe."""

RECIPE_DOC = (
    'Recipe JSON: {"start_url": "https://…" (or "start_urls": [...]), "item_selector": "CSS of the repeated block", '
    '"fields": {"name": "CSS inside the block" | "CSS@attr" (e.g. "h3 a@href", "@data-id" for the block itself) | '
    '{"selector", "attr": "text|html|<attr>", "absolute": bool, "all": bool, "regex"}}, '
    '"next_page_selector": "CSS of the next-page link" (optional), "fetcher": "http" (default, fast) | "browser" '
    '(stealth Chromium for JS pages or bot protection), "fetch_options": {...} (Scrapling options, e.g. '
    '{"solve_cloudflare": true, "wait_selector": ".item"} for browser, {"impersonate": "firefox"} for http), '
    '"max_pages": 20, "max_items": null, "delay_s": 1.0, "dedupe_key": "field name", "description": "…", '
    '"detail": {"container": "CSS of the window that opens after clicking an item, e.g. [role=dialog]", '
    '"fields": {...same syntax, read from that window}, "click": "CSS inside the item to click (default: item)", '
    '"close": "Escape" | "CSS of close button"} (browser only: for data shown only after a click)}. '
    'Prefer selectors that survive redesigns: tags, roles, attributes, :has() (e.g. "div:has(> h4)", '
    '"a[href^=http]") over generated classes like sc-xYz/css-1abc.'
)


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _short_rows(rows: list[dict], n: int = 3, limit: int = 120) -> list[dict]:
    return [{k: (v if len(v) <= limit else v[: limit - 1] + "…") for k, v in r.items()} for r in rows[:n]]


def build_server(settings: Settings | None = None) -> MCPServer:
    s = settings or Settings.from_env()
    store = RecipeStore(s.recipes_dir)
    jobs = JobManager(s, store)
    mcp = MCPServer(name="cheap-scrapling", instructions=INSTRUCTIONS)

    def guard(fn):
        """Expected problems (bad recipe, unknown name) come back as a short message, not a stack trace."""
        async def wrapper(*a, **kw):
            try:
                return await fn(*a, **kw)
            except RecipeError as e:
                return f"Błąd: {e}"
        wrapper.__name__, wrapper.__doc__, wrapper.__annotations__ = fn.__name__, fn.__doc__, fn.__annotations__
        wrapper.__wrapped__ = fn
        return wrapper

    @mcp.tool(structured_output=False)
    @guard
    async def find_recipe(url: str) -> str:
        """Call FIRST for any scraping request. Returns saved recipes for this site (best path match first), or none."""
        found = store.find(url)
        if not found:
            return "Brak przepisu dla tej strony. Następny krok: inspect_page(url)."
        return _dump(found)

    @mcp.tool(structured_output=False)
    @guard
    async def inspect_page(url: str, fetcher: str = "http", css_selector: str | None = None,
                           fetch_options: dict | None = None, click: str | None = None, max_chars: int = 4000) -> str:
        """Compact outline of a page for choosing selectors: repeated blocks with field selectors, and next-page links.
        Use css_selector to zoom into one region. fetcher: "http" or "browser". click (browser only): CSS of an
        element to click first, e.g. the first item, then css_selector="[role=dialog]" shows the window it opens."""
        _check_url(url)
        if fetcher not in FETCHERS:
            raise RecipeError(f"fetcher musi być jednym z {FETCHERS}.")
        parse_recipe({"start_url": url, "item_selector": "x", "fields": {"x": "x"}, "fetcher": fetcher,
                      "fetch_options": fetch_options or {}})  # validates the options
        action = None
        if click:
            if fetcher != "browser":
                raise RecipeError("click działa tylko z fetcher=\"browser\".")

            def action(p):
                p.locator(click).first.click(timeout=10000)
                p.wait_for_timeout(1000)

        page = await anyio.to_thread.run_sync(fetch_one, url, fetcher, fetch_options, action)
        st = status_of(page)
        text = page_outline(page, url, st, fetcher, css_selector, max(500, min(max_chars, 12000)))
        return text + (("\n" + blocked_hint(st, fetcher).strip()) if blocked_hint(st, fetcher) else "")

    @mcp.tool(structured_output=False, description=(
        "Run a recipe on ONE page (default: its first start URL) and show 3 sample rows, row count, the share of "
        "empty values per field and the next-page URL found. With detail only 3 items are clicked. Nothing is saved. " + RECIPE_DOC))
    @guard
    async def test_recipe(recipe: dict, url: str | None = None) -> str:
        r = parse_recipe(recipe)
        target = _check_url(url) if url else r.start_urls[0]

        def run_one():
            with open_fetcher(r.fetcher, r.fetch_options) as get:
                return scrape_page(get, target, r, 3 if r.detail else NO_LIMIT)

        res = await anyio.to_thread.run_sync(run_one)
        page, rows, st = res.page, res.rows, status_of(res.page)
        out = {"status": st, "items_on_page": res.total_items, "sample": _short_rows(rows),
               "empty_ratio": empty_ratio(rows), "next_page": next_page_url(page, r.next_page_selector)}
        if r.detail:
            out["detail_tested_on"] = len(rows)
            if res.detail_errors:
                out["detail_errors"] = res.detail_errors
        if not rows:
            out["hint"] = "item_selector nic nie znalazł; sprawdź inspect_page." + blocked_hint(st, r.fetcher)
        elif r.next_page_selector and not out["next_page"]:
            out["hint"] = "next_page_selector nie znalazł linku (ostatnia strona albo zły selektor)."
        return _dump(out)

    @mcp.tool(structured_output=False)
    @guard
    async def save_recipe(name: str, recipe: dict, overwrite: bool = False) -> str:
        """Save a tested recipe (same JSON as test_recipe) under a short slug name (a-z, 0-9, - _), e.g. "books-toscrape-catalogue"."""
        store.save(check_name(name), parse_recipe(recipe), overwrite)
        return f"Zapisano przepis „{name}”. Następny krok: run_recipe(\"{name}\")."

    @mcp.tool(structured_output=False)
    @guard
    async def run_recipe(name: str, max_pages: int | None = None, start_urls: list[str] | None = None,
                         max_items: int | None = None) -> str:
        """Start scraping with a saved recipe in the background (no AI, results go to CSV). Returns job_id; check
        job_status every 15-30 s. start_urls overrides the recipe's start URLs (e.g. another category, same layout);
        max_items stops after that many rows."""
        if start_urls:
            start_urls = [_check_url(u) for u in start_urls]
        job = jobs.start(name, max_pages, start_urls, max_items)
        return _dump({k: job[k] for k in ("job_id", "status", "max_pages")})

    @mcp.tool(structured_output=False)
    @guard
    async def job_status(job_id: str) -> str:
        """Progress of a run: status (queued/running/done/failed), pages, items, CSV path, warnings, error."""
        job = jobs.status(job_id)
        return _dump({k: v for k, v in job.items() if v not in (None, [], "")})

    @mcp.tool(structured_output=False)
    @guard
    async def list_recipes() -> str:
        """All saved recipes with their fields and last run."""
        names = store.names()
        return _dump([store.summary(n) for n in names]) if names else "Brak zapisanych przepisów."

    mcp.jobs = jobs  # type: ignore[attr-defined]  # for tests
    return mcp


def main() -> None:
    server = build_server()
    if "--http" in sys.argv:
        server.run("streamable-http")
    else:
        server.run("stdio")
