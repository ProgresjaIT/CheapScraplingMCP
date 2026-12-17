"""MCP server: the AI designs a recipe once, then recipes run without AI and write CSV files."""

from __future__ import annotations

import csv
import json
import re
import sys
import time
from typing import Any

import anyio
from mcp.server import MCPServer

from cheap_scrapling.config import Settings
from cheap_scrapling.diagnose import diagnose
from cheap_scrapling.extract import empty_ratio, next_page_url
from cheap_scrapling.fetch import blocked_hint, fetch_one, open_fetcher, status_of
from cheap_scrapling.recipes import FETCHERS, RecipeError, RecipeStore, _check_url, check_name, parse_recipe
from cheap_scrapling.runner import JobManager
from cheap_scrapling.scrape import NO_LIMIT, scrape_page
from cheap_scrapling.skeleton import page_outline

INSTRUCTIONS = """Cheap scraping: work out selectors once, then scrape without reading pages.
Workflow: find_recipe(url) first. If a recipe fits, run_recipe(name), then job_status(job_id) (it waits for the job itself; do not sleep).
Otherwise: inspect_page(url) -> test_recipe(its draft recipe), fix what "problems" names -> save_recipe -> run_recipe.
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
    '"close": "Escape" | "CSS of close button"} (browser only: for data shown only after a click), '
    '"detail_page": {"url_field": "item field with the link", "fields": {...read from that page}} (item links to its '
    'own page), "load_more": {"mode": "scroll"} | {"mode": "button", "button": "CSS"} (browser only: list grows on '
    'scroll / "show more"), "only_new": true (skip records already in earlier CSVs; needs dedupe_key)}. '
    'Prefer selectors that survive redesigns: tags, roles, attributes, :has() (e.g. "div:has(> h4)", '
    '"a[href^=http]") over generated classes like sc-xYz/css-1abc.'
)


MAX_WAIT_S = 55  # below the usual 60 s tool-call timeouts of MCP clients
RUN_NAME = re.compile(r"^\d{8}-\d{6}(-\d+)?\.csv$")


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
        """Compact outline of a page for choosing selectors: repeated blocks with field selectors, next-page links
        and a draft recipe to pass straight to test_recipe.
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
        "empty values per field, the next-page URL found and, when something is off, \"problems\" naming the broken "
        "selector plus the first item's outline (fix it from that, no new inspect_page needed). With detail or "
        "detail_page only 3 items are opened. Nothing is saved. " + RECIPE_DOC))
    @guard
    async def test_recipe(recipe: dict, url: str | None = None) -> str:
        r = parse_recipe(recipe)
        target = _check_url(url) if url else r.start_urls[0]

        slow = bool(r.detail or r.detail_page)

        def run_one():
            with open_fetcher(r.fetcher, r.fetch_options) as get:
                return scrape_page(get, target, r, 3 if slow else NO_LIMIT, None, s.min_delay_s if r.detail_page else 0)

        res = await anyio.to_thread.run_sync(run_one)
        page, rows, st = res.page, res.rows, status_of(res.page)
        out = {"status": st, "items_on_page": res.total_items, "sample": _short_rows(rows),
               "empty_ratio": empty_ratio(rows), "next_page": next_page_url(page, r.next_page_selector)}
        if res.load_more:
            out["load_more"] = res.load_more
        if slow:
            out["details_tested_on"] = len(rows)
            if res.detail_errors:
                out["detail_errors"] = res.detail_errors
        out.update(diagnose(page, r, rows, res.total_items))
        if not res.total_items and blocked_hint(st, r.fetcher):
            out["hint"] = blocked_hint(st, r.fetcher).strip()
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
                         max_items: int | None = None, only_new: bool | None = None) -> str:
        """Start scraping with a saved recipe in the background (no AI, results go to CSV). Returns job_id; check
        job_status every 15-30 s. start_urls overrides the recipe's start URLs (e.g. another category, same layout);
        max_items stops after that many rows; only_new=true keeps only records not in earlier CSVs of this recipe."""
        if start_urls:
            start_urls = [_check_url(u) for u in start_urls]
        job = jobs.start(name, max_pages, start_urls, max_items, only_new)
        return _dump({k: job[k] for k in ("job_id", "status", "max_pages")})

    @mcp.tool(structured_output=False)
    @guard
    async def job_status(job_id: str, wait_s: int = 25) -> str:
        """Status of a run: waits up to wait_s seconds (max 55) for it to finish, so do not sleep between calls.
        Returns status (queued/running/done/failed), pages, items, CSV path, warnings, error and, when done,
        3 sample rows. Call again while status is queued/running."""
        deadline = time.monotonic() + min(max(int(wait_s), 0), MAX_WAIT_S)
        job = jobs.status(job_id)
        while job["status"] in ("queued", "running") and time.monotonic() < deadline:
            await anyio.sleep(1)
            job = jobs.status(job_id)
        out = {k: v for k, v in job.items() if v not in (None, [], "") and k != "csv_path"}
        sample = jobs.sample(job)
        if sample:
            out["sample"] = _short_rows(sample)
        return _dump(out)

    @mcp.tool(structured_output=False)
    @guard
    async def preview_results(name: str, offset: int = 0, rows: int = 5, run: str | None = None) -> str:
        """Rows of a recipe's CSV without opening files: offset (0 = first row), rows (max 50). run: a CSV file name
        from an earlier run (default: latest.csv). Use it to show the user results; the files are not visible to you."""
        folder = s.output_dir / check_name(name)
        if run and not RUN_NAME.match(run):
            raise RecipeError("run: nazwa pliku z uruchomienia, np. 20261216-125131.csv.")
        path = folder / (run or "latest.csv")
        if not path.is_file():
            runs = sorted(f.name for f in folder.glob("*.csv")) if folder.is_dir() else []
            raise RecipeError(f"Brak pliku {path.name} dla „{name}”." + (f" Dostępne: {runs}." if runs else " Przepis nie był jeszcze uruchamiany."))
        offset, rows = max(0, int(offset)), min(max(1, int(rows)), 50)

        def read():
            picked, total = [], 0
            with open(path, newline="", encoding="utf-8-sig") as fh:
                for i, r in enumerate(csv.DictReader(fh)):
                    total += 1
                    if offset <= i < offset + rows:
                        r.pop("_source_url", None)
                        picked.append(r)
            return picked, total

        picked, total = await anyio.to_thread.run_sync(read)
        return _dump({"file": s.display_path(path), "total_rows": total, "offset": offset,
                      "rows": _short_rows(picked, n=len(picked))})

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
