"""Browser-only: click every item, read the window that opens (modal, side panel), close it.

Runs inside Scrapling's page_action, i.e. in the same stealth browser page, with the Patchright sync API.
"""

from __future__ import annotations

from typing import Any

from scrapling import Selector

from cheap_scrapling.extract import extract_field
from cheap_scrapling.recipes import Recipe


def _close(page: Any, spec, box) -> None:
    try:
        if spec.close.lower() in ("escape", "esc"):
            page.keyboard.press("Escape")
        else:
            page.locator(spec.close).first.click(timeout=spec.timeout_ms)
        box.wait_for(state="hidden", timeout=spec.timeout_ms)
    except Exception:  # noqa: BLE001 - a window that will not close is reported by the next click failing
        pass


def collect_details(page: Any, recipe: Recipe, limit: int) -> tuple[list[dict | None], list[str]]:
    """Returns one dict per item (None when its window did not open), in document order, and error messages."""
    spec = recipe.detail
    rows: list[dict | None] = []
    errors: list[str] = []
    # page_action runs before Scrapling's own wait_selector, so wait for the content here
    wait_for = recipe.fetch_options.get("wait_selector") or recipe.item_selector
    try:
        page.locator(wait_for).first.wait_for(state="attached", timeout=max(spec.timeout_ms, 10000))
    except Exception:  # noqa: BLE001 - no items: the caller reports 0 items with a hint
        return rows, errors
    items = page.locator(recipe.item_selector)
    count = min(items.count(), limit)
    for i in range(count):
        item = items.nth(i)
        target = item.locator(spec.click).first if spec.click else item
        box = page.locator(spec.container).last
        try:
            target.scroll_into_view_if_needed(timeout=spec.timeout_ms)
            target.click(timeout=spec.timeout_ms)
            box.wait_for(state="visible", timeout=spec.timeout_ms)
            if spec.wait_ms:
                page.wait_for_timeout(spec.wait_ms)
            html = box.evaluate("e => e.outerHTML")
            sel = Selector(html, url=page.url)
            node = (sel.css("body > *") or [sel])[0]
            rows.append({name: extract_field(node, f, sel) for name, f in spec.fields.items()})
        except Exception as e:  # noqa: BLE001 - one broken item must not stop the others
            rows.append(None)
            if len(errors) < 5:
                errors.append(f"element {i + 1}: {type(e).__name__}: {str(e).splitlines()[0][:160]}")
        finally:
            _close(page, spec, box)
    return rows, errors
