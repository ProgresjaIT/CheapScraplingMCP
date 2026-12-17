"""One page of a recipe: fetch it (scrolling / "show more" first if needed), extract the items, then add fields
from a window opened by clicking each item (detail) or from each item's own page (detail_page)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from cheap_scrapling.extract import extract_field, extract_items
from cheap_scrapling.fetch import status_of
from cheap_scrapling.recipes import Recipe

NO_LIMIT = 10**9


@dataclass
class PageResult:
    page: Any
    rows: list[dict[str, str]]  # new rows only (known ones skipped), at most `limit`
    total_items: int  # items on the page, before skipping and limits
    known_skipped: int = 0  # items skipped because their key was already seen
    detail_failed: int = 0  # items whose window / detail page could not be read
    detail_errors: list[str] = field(default_factory=list)
    load_more: dict | None = None  # {"rounds": n, "items": n} when the page was scrolled / expanded


def _key_field(recipe: Recipe):
    """The dedupe field when it can be read from the list itself (before clicking or opening anything)."""
    return recipe.fields.get(recipe.dedupe_key) if recipe.dedupe_key else None


def scrape_page(get: Callable, url: str, recipe: Recipe, limit: int = NO_LIMIT, seen: set[str] | None = None,
                delay_s: float = 0.0) -> PageResult:
    holder: dict = {}
    action = None
    if recipe.load_more or recipe.detail:
        from cheap_scrapling.details import collect_details, fingerprint, load_more

        def action(p):
            try:
                if recipe.load_more:
                    holder["load_more"] = load_more(p, recipe, limit if not seen else NO_LIMIT)
                if recipe.detail:
                    holder["rows"], holder["errors"] = collect_details(p, recipe, limit, seen or set())
            except Exception as e:  # noqa: BLE001 - reported below instead of being swallowed by Scrapling
                holder.setdefault("errors", []).append(f"{type(e).__name__}: {str(e).splitlines()[0][:200]}")

    page = get(url, action)
    all_rows = extract_items(page, recipe)
    result = PageResult(page, [], len(all_rows), load_more=holder.get("load_more"))
    result.detail_errors = list(holder.get("errors", []))
    details: dict[str, list] = holder.get("rows", {})
    key_field = _key_field(recipe)
    not_clicked = 0

    for row in all_rows:
        if len(result.rows) >= limit:
            break
        if seen and key_field and row.get(recipe.dedupe_key) and row[recipe.dedupe_key] in seen:
            result.known_skipped += 1
            continue
        if recipe.detail:
            slot = details.get(fingerprint({k: row[k] for k in recipe.fields}))
            if slot is None:  # the browser never clicked this item
                not_clicked += 1
            d = slot.pop(0) if slot else None
            if d is None:
                result.detail_failed += 1
            row.update(d or dict.fromkeys(recipe.detail.fields, ""))
        result.rows.append(row)

    if not_clicked and len(result.detail_errors) < 5:
        result.detail_errors.append(f"{not_clicked} elementów nie zostało klikniętych: nie było ich jeszcze na stronie, "
                                    f"gdy przeglądarka klikała (lista doładowuje się? dodaj load_more albo wait_selector).")
    if recipe.detail_page:
        _add_detail_pages(get, recipe, result, delay_s)
    return result


def _add_detail_pages(get: Callable, recipe: Recipe, result: PageResult, delay_s: float) -> None:
    spec = recipe.detail_page
    for n, row in enumerate(result.rows):
        link = row.get(spec.url_field, "")
        values = dict.fromkeys(spec.fields, "")
        if link.startswith(("http://", "https://")):
            if delay_s:
                time.sleep(delay_s)
            try:
                sub = get(link, None)
                if status_of(sub) >= 400:
                    raise RuntimeError(f"status {status_of(sub)}")
                values = {name: extract_field(sub, f, sub) for name, f in spec.fields.items()}
            except Exception as e:  # noqa: BLE001 - one broken detail page must not stop the run
                result.detail_failed += 1
                if len(result.detail_errors) < 5:
                    result.detail_errors.append(f"{link}: {type(e).__name__}: {str(e).splitlines()[0][:160]}")
        else:
            result.detail_failed += 1
            if len(result.detail_errors) < 5:
                result.detail_errors.append(f"wiersz {n + 1}: pole „{spec.url_field}” nie zawiera adresu http(s): {link[:80]!r}")
        row.update(values)
