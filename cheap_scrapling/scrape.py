"""One page of a recipe: fetch, extract item fields, and (browser recipes with detail) click into every item."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from cheap_scrapling.extract import extract_items
from cheap_scrapling.recipes import Recipe

NO_LIMIT = 10**9


@dataclass
class PageResult:
    page: Any
    rows: list[dict[str, str]]
    total_items: int  # items on the page, before any limit
    detail_failed: int = 0  # items whose window did not open
    detail_errors: list[str] = field(default_factory=list)


def scrape_page(get: Callable, url: str, recipe: Recipe, limit: int = NO_LIMIT) -> PageResult:
    holder: dict = {}
    action = None
    if recipe.detail:
        from cheap_scrapling.details import collect_details

        def action(p):
            try:
                holder["rows"], holder["errors"] = collect_details(p, recipe, limit)
            except Exception as e:  # noqa: BLE001 - reported below instead of being swallowed by Scrapling
                holder["errors"] = [f"{type(e).__name__}: {str(e).splitlines()[0][:200]}"]

    page = get(url, action)
    rows = extract_items(page, recipe)
    total = len(rows)
    rows = rows[:limit]
    result = PageResult(page, rows, total)
    if recipe.detail:
        details = holder.get("rows", [])
        result.detail_errors = holder.get("errors", [])
        for i, r in enumerate(rows):
            d = details[i] if i < len(details) else None
            if d is None:
                result.detail_failed += 1
            r.update(d or dict.fromkeys(recipe.detail.fields, ""))
    return result
