"""Browser-only steps that run inside Scrapling's page_action (same stealth page, Patchright sync API):
growing the list (scroll / "show more") and clicking every item to read the window it opens."""

from __future__ import annotations

import json
import time
from typing import Any

from scrapling import Selector

from cheap_scrapling.extract import extract_field
from cheap_scrapling.recipes import Recipe

STALE_ROUNDS = 2  # stop after this many rounds without new items
SETTLE_POLL_MS = 500  # how often to recount items while waiting for the list to stop growing
SETTLE_MAX_S = 15  # longest wait for a list that keeps growing


def fingerprint(values: dict[str, str]) -> str:
    """Identifies an item by its own field values, so a window read in the browser is matched to the same item
    in the parsed page even when the list's order or length changed in between."""
    return json.dumps(values, ensure_ascii=False, sort_keys=True)


def item_values(locator: Any, recipe: Recipe, url: str) -> dict[str, str]:
    sel, node = _fragment(locator, url)
    return {name: extract_field(node, f, sel) for name, f in recipe.fields.items()}


def wait_until_settled(page: Any, items: Any) -> int:
    """Waits until the number of items stops changing (lists rendered in batches by JavaScript)."""
    last, stable, end = -1, 0, time.monotonic() + SETTLE_MAX_S
    while time.monotonic() < end:
        n = items.count()
        if n == last:
            stable += 1
            if stable >= 2:
                break
        else:
            last, stable = n, 0
        page.wait_for_timeout(SETTLE_POLL_MS)
    return last


def _wait_for_items(page: Any, recipe: Recipe, timeout_ms: int) -> bool:
    # page_action runs before Scrapling's own wait_selector, so wait for the content here
    wait_for = recipe.fetch_options.get("wait_selector") or recipe.item_selector
    try:
        page.locator(wait_for).first.wait_for(state="attached", timeout=max(timeout_ms, 10000))
        return True
    except Exception:  # noqa: BLE001 - no items: the caller reports 0 items with a hint
        return False


def _fragment(locator: Any, url: str):
    """A Scrapling Selector for one element (outerHTML), plus the element node inside it."""
    sel = Selector(locator.evaluate("e => e.outerHTML"), url=url)
    return sel, (sel.css("body > *") or [sel])[0]


def load_more(page: Any, recipe: Recipe, target: int) -> dict:
    """Scrolls to the bottom or clicks "show more" until no new items appear, max_rounds is reached or there
    are at least `target` items."""
    spec = recipe.load_more
    if not _wait_for_items(page, recipe, 10000):
        return {"rounds": 0, "items": 0}
    items = page.locator(recipe.item_selector)
    count, stale, rounds = items.count(), 0, 0
    while rounds < spec.max_rounds and count < target:
        if spec.mode == "button":
            button = page.locator(spec.button).first
            try:
                if not button.is_visible():
                    break
                button.scroll_into_view_if_needed(timeout=5000)
                button.click(timeout=5000)
            except Exception:  # noqa: BLE001 - button gone or covered: nothing more to load
                break
        else:
            page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
            page.mouse.wheel(0, 4000)
        rounds += 1
        page.wait_for_timeout(spec.wait_ms)
        new = items.count()
        if new <= count:
            stale += 1
            if stale >= STALE_ROUNDS:
                break
        else:
            stale, count = 0, new
    return {"rounds": rounds, "items": count}


def _close(page: Any, spec, box) -> None:
    try:
        if spec.close.lower() in ("escape", "esc"):
            page.keyboard.press("Escape")
        else:
            page.locator(spec.close).first.click(timeout=spec.timeout_ms)
        box.wait_for(state="hidden", timeout=spec.timeout_ms)
    except Exception:  # noqa: BLE001 - a window that will not close is reported by the next click failing
        pass


def collect_details(page: Any, recipe: Recipe, limit: int, seen: set[str]) -> tuple[dict[str, list], list[str]]:
    """Clicks items in document order and reads the window each one opens. Items whose dedupe key is in `seen`
    are not clicked. Returns {fingerprint of the item: [fields, or None if its window did not open], ...} (a list,
    in case two items look the same) and error messages."""
    spec = recipe.detail
    rows: dict[str, list] = {}
    errors: list[str] = []
    if not _wait_for_items(page, recipe, spec.timeout_ms):
        return rows, errors
    key = recipe.dedupe_key if (seen and recipe.dedupe_key in recipe.fields) else None
    items = page.locator(recipe.item_selector)
    if not recipe.load_more:  # load_more already waited for the list to stop growing
        wait_until_settled(page, items)
    clicked, i = 0, 0
    while clicked < limit and i < items.count():
        item = items.nth(i)
        i += 1
        values = item_values(item, recipe, page.url)
        if key and values.get(key) in seen:
            continue
        clicked += 1
        slot = rows.setdefault(fingerprint(values), [])
        target = item.locator(spec.click).first if spec.click else item
        box = page.locator(spec.container).last
        try:
            target.scroll_into_view_if_needed(timeout=spec.timeout_ms)
            target.click(timeout=spec.timeout_ms)
            box.wait_for(state="visible", timeout=spec.timeout_ms)
            if spec.wait_ms:
                page.wait_for_timeout(spec.wait_ms)
            sel, node = _fragment(box, page.url)
            slot.append({name: extract_field(node, f, sel) for name, f in spec.fields.items()})
        except Exception as e:  # noqa: BLE001 - one broken item must not stop the others
            slot.append(None)
            if len(errors) < 5:
                errors.append(f"element {i}: {type(e).__name__}: {str(e).splitlines()[0][:160]}")
        finally:
            _close(page, spec, box)
    return rows, errors
