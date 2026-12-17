"""Tells the AI exactly what is wrong with a recipe on one page, so it can fix it without another inspect_page."""

from __future__ import annotations

from typing import Any

from lxml import html as lhtml
from lxml.etree import ParserError

from cheap_scrapling.extract import extract_field
from cheap_scrapling.recipes import Recipe
from cheap_scrapling.skeleton import _outline, find_groups

MAX_CHECK = 20  # items inspected per field


def diagnose(page: Any, recipe: Recipe, rows: list[dict], total_items: int) -> dict:
    """{"problems": [...], "item_outline": [...]} for whatever looks wrong; {} when everything looks fine."""
    out: dict = {}
    problems: list[str] = []
    try:
        root = lhtml.fromstring(page.html_content)
    except (ParserError, ValueError):
        return {"problems": ["Pusta lub nieczytelna odpowiedź strony."]}

    if total_items == 0:
        groups = find_groups(root)[:3]
        cands = ", ".join(f"{g['selector']} (×{g['count']})" for g in groups) or "brak"
        problems.append(f"item_selector {recipe.item_selector!r} nie znalazł żadnego elementu. Kandydaci: {cands}.")
        out["problems"] = problems
        return out

    items = page.css(recipe.item_selector)[:MAX_CHECK]
    n = len(items)
    for name, f in recipe.fields.items():
        matched = sum(1 for it in items if (it.css(f.selector) if f.selector else [it]))
        values = [extract_field(it, f, page) for it in items]
        filled = sum(1 for v in values if v)
        where = f"selektor {f.selector!r}" if f.selector else "sam element"
        if matched == 0:
            problems.append(f"Pole „{name}”: {where} nie pasuje w żadnym z {n} elementów.")
        elif filled == 0:
            hint = f"atrybut {f.attr!r} pusty/nieobecny" if f.attr not in ("text", "html") else "brak tekstu (może jest w atrybucie: title, alt, href?)"
            hint += ", albo regex nic nie wyciąga" if f.regex else ""
            problems.append(f"Pole „{name}”: {where} pasuje w {matched}/{n}, ale wartość pusta: {hint}.")
        elif matched < n:
            problems.append(f"Pole „{name}”: pasuje tylko w {matched}/{n} elementach (OK, jeśli to pole bywa puste).")

    extra = recipe.extra_fields
    tested = [r for r in rows if r]
    if extra and tested:
        kind = "detail" if recipe.detail else "detail_page"
        for name in extra:
            if not any(r.get(name) for r in tested):
                problems.append(f"{kind}.fields „{name}”: puste we wszystkich {len(tested)} sprawdzonych elementach.")

    if problems:
        out["problems"] = problems
        if any(p.startswith("Pole") and "OK, jeśli" not in p for p in problems):
            try:
                first = root.cssselect(recipe.item_selector)
            except Exception:  # noqa: BLE001 - selector the lxml translator does not support
                first = []
            if first:
                out["item_outline"] = [line.strip() for line in _outline(first[0], 14)]
    return out
