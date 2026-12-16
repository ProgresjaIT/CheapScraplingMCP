"""Turns a fetched page into rows using a recipe's selectors. No AI involved."""

from __future__ import annotations

import re
from typing import Any

from cheap_scrapling.recipes import TEXT, FieldSpec, Recipe

_WS = re.compile(r"\s+")


def _value(node: Any, f: FieldSpec, page: Any) -> str:
    if f.attr == TEXT:
        val = node.get_all_text(separator=" ", strip=True)
    elif f.attr == "html":
        val = node.html_content
    else:
        val = node.attrib.get(f.attr, "") or ""
    val = _WS.sub(" ", str(val)).strip()
    if f.regex and val:
        m = re.search(f.regex, val)
        val = (m.group(1) if m and m.groups() else m.group(0) if m else "").strip()
    if f.absolute and val:
        val = page.urljoin(val)
    return val


def extract_field(item: Any, f: FieldSpec, page: Any) -> str:
    nodes = item.css(f.selector) if f.selector else [item]
    if not nodes:
        return ""
    values = [_value(n, f, page) for n in (nodes if f.all else nodes[:1])]
    return " | ".join(v for v in values if v)


def extract_items(page: Any, recipe: Recipe) -> list[dict[str, str]]:
    return [{name: extract_field(item, f, page) for name, f in recipe.fields.items()} for item in page.css(recipe.item_selector)]


def next_page_url(page: Any, selector: str | None) -> str | None:
    if not selector:
        return None
    for node in page.css(selector):
        href = node.attrib.get("href") or node.attrib.get("data-href")
        if href and not href.startswith(("javascript:", "#")):
            return page.urljoin(href)
    return None


def empty_ratio(rows: list[dict[str, str]]) -> dict[str, float]:
    if not rows:
        return {}
    return {k: round(sum(1 for r in rows if not r.get(k)) / len(rows), 2) for k in rows[0]}
