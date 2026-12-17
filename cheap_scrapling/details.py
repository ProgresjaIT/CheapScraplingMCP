"""Browser-only steps that run inside Scrapling's page_action (same stealth page, Patchright sync API):
growing the list (scroll / "show more") and clicking every item to read the window it opens."""

from __future__ import annotations

from typing import Any

from scrapling import Selector

from cheap_scrapling.extract import extract_field
from cheap_scrapling.recipes import Recipe

STALE_ROUNDS = 2  # stop after this many rounds without new items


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


def collect_details(page: Any, recipe: Recipe, limit: int, seen: set[str]) -> tuple[dict[int, dict | None], list[str]]:
    """Clicks items in document order and reads the window each one opens. Items whose dedupe key is in `seen`
    are not clicked. Returns {item index: fields or None if the window did not open} and error messages."""
    spec = recipe.detail
    rows: dict[int, dict | None] = {}
    errors: list[str] = []
    if not _wait_for_items(page, recipe, spec.timeout_ms):
        return rows, errors
    key_field = recipe.fields.get(recipe.dedupe_key) if (seen and recipe.dedupe_key) else None
    items = page.locator(recipe.item_selector)
    clicked = 0
    for i in range(items.count()):
        if clicked >= limit:
            break
        item = items.nth(i)
        if key_field:
            sel, node = _fragment(item, page.url)
            if extract_field(node, key_field, sel) in seen:
                continue
        clicked += 1
        target = item.locator(spec.click).first if spec.click else item
        box = page.locator(spec.container).last
        try:
            target.scroll_into_view_if_needed(timeout=spec.timeout_ms)
            target.click(timeout=spec.timeout_ms)
            box.wait_for(state="visible", timeout=spec.timeout_ms)
            if spec.wait_ms:
                page.wait_for_timeout(spec.wait_ms)
            sel, node = _fragment(box, page.url)
            rows[i] = {name: extract_field(node, f, sel) for name, f in spec.fields.items()}
        except Exception as e:  # noqa: BLE001 - one broken item must not stop the others
            rows[i] = None
            if len(errors) < 5:
                errors.append(f"element {i + 1}: {type(e).__name__}: {str(e).splitlines()[0][:160]}")
        finally:
            _close(page, spec, box)
    return rows, errors
