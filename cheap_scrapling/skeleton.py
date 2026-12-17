"""A compact outline of a page, so an AI can pick selectors without reading the whole HTML.

It looks for blocks repeated under one parent (product cards, table rows, listings), shows the
first one field by field with a CSS selector for each, and lists likely "next page" links.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

from lxml import html as lhtml
from lxml.etree import ParserError

SKIP = {"script", "style", "noscript", "svg", "iframe", "template", "link", "meta", "head", "path", "br", "hr",
        "option", "source", "picture", "use", "symbol", "defs", "g"}
CHROME_TAGS = {"nav", "header", "footer", "aside"}
CHROME_WORDS = re.compile(r"nav|menu|footer|header|breadcrumb|cookie|sidebar|newsletter|social", re.I)
CSS_IDENT = re.compile(r"^-?[_a-zA-Z][_a-zA-Z0-9-]{0,40}$")
HASHED = re.compile(r"\d{3,}|^(css|sc|jsx|svelte|emotion)-|__[a-zA-Z0-9]{5,}$")
# styled-components / CSS-in-JS hashes such as eRZbPQ, iPIfgO, jqUtEl: short, no separators, several capitals
STYLED_HASH = re.compile(r"^(?=[A-Za-z]{4,8}$)(?=(?:[^A-Z]*[A-Z]){2})[a-z]")


def _is_generated(c: str) -> bool:
    return bool(HASHED.search(c) or STYLED_HASH.match(c))
NEXT_WORDS = re.compile(r"^(next|następn\w*|dalej|więcej|›|»|>|→|load more|show more|pokaż więcej)\b", re.I)
ATTRS = ("href", "src", "title", "alt", "datetime", "content", "value", "aria-label")


def _classes(el) -> list[str]:
    raw = (el.get("class") or "").split()
    # styled-components put a hash next to its sc- class (sc-fbIUUY iTgpgq): treat plain words beside it as hashes too
    css_in_js = any(c.startswith(("sc-", "css-", "jsx-", "emotion-")) for c in raw)
    return [c for c in raw if CSS_IDENT.match(c) and not _is_generated(c)
            and not (css_in_js and re.fullmatch(r"[A-Za-z]{4,10}", c) and c != c.lower())]


def sig(el) -> str:
    """tag.class1.class2 (at most 2 stable classes)."""
    return el.tag + "".join("." + c for c in _classes(el)[:2])


def _text(el, limit: int = 70) -> str:
    t = " ".join(" ".join(el.itertext()).split())
    return t if len(t) <= limit else t[: limit - 1] + "…"


def _short(v: str, limit: int = 50) -> str:
    v = " ".join(v.split())
    return v if len(v) <= limit else v[: limit - 1] + "…"


def _in_chrome(el) -> bool:
    for a in el.iterancestors():
        if a.tag in CHROME_TAGS or CHROME_WORDS.search((a.get("class") or "") + " " + (a.get("id") or "")):
            return True
    return False


def _elements(parent):
    return [c for c in parent if isinstance(c.tag, str) and c.tag not in SKIP]


def _count(root, selector: str) -> int:
    try:
        return len(root.cssselect(selector))
    except Exception:  # selector the cssselect translator does not support
        return -1


def _generated_class(el) -> str | None:
    for c in (el.get("class") or "").split():
        if CSS_IDENT.match(c) and _is_generated(c):
            return c
    return None


def _structural(member) -> list[str]:
    """Selectors built from what is inside the item (tags, stable classes), not from generated class names."""
    out = []
    for c in _elements(member)[:6]:
        out.append(f"{member.tag}:has(> {sig(c)})")
        for g in _elements(c)[:4]:
            out.append(f"{member.tag}:has(> {sig(c)} > {sig(g)})")
    return out


def _item_selector(root, parent, s: str, n_local: int, member) -> tuple[str, bool]:
    """The shortest selector that finds these items without dragging in unrelated elements.
    Returns (selector, uses_generated_class). Stable options first: generated classes change on redeploys."""
    fits = lambda sel: 0 < _count(root, sel) <= n_local * 1.5  # noqa: E731
    if fits(s):
        return s, False
    if parent.get("id") and CSS_IDENT.match(parent.get("id")) and not _is_generated(parent.get("id")):
        return f"#{parent.get('id')} > {s}", False
    ps = sig(parent)
    if "." in ps and fits(f"{ps} > {s}"):
        return f"{ps} > {s}", False
    exact = [c for c in _structural(member) if _count(root, c) == n_local]
    if exact:
        return min(exact, key=len), False
    gp = parent.getparent()
    if gp is not None and "." in sig(gp) and fits(f"{sig(gp)} > {ps} > {s}"):
        return f"{sig(gp)} > {ps} > {s}", False
    gen = _generated_class(member)
    if gen and fits(f"{member.tag}.{gen}"):
        return f"{member.tag}.{gen}", True
    return s, False


def _relative(member, d) -> str:
    """Selector of d relative to the item: its own tag.class, plus ancestors until it is unambiguous."""
    parts, el = [], d
    while el is not None and el is not member and len(parts) < 3:
        parts.insert(0, sig(el))
        sel = " ".join(parts)
        if _count(member, sel) == 1:
            return sel
        el = el.getparent()
    return " ".join(parts)


def _outline(member, max_lines: int) -> list[str]:
    lines = []
    for d in member.iter():
        if not isinstance(d.tag, str) or d.tag in SKIP:
            continue
        has_child_text = any(isinstance(c.tag, str) and c.tag not in SKIP and _text(c) for c in d)
        text = _text(d) if not has_child_text else _short(d.text or "", 70)
        attrs = {a: d.get(a) for a in ATTRS if d.get(a)}
        attrs.update([(k, v) for k, v in d.attrib.items() if k.startswith("data-") and v][:2])
        if not text and not attrs:
            continue
        rel = "(item)" if d is member else _relative(member, d)
        n = _count(member, rel) if d is not member else 1
        a = " ".join(f'{k}="{_short(v)}"' for k, v in attrs.items())
        lines.append(f"   {rel}{f' ×{n}' if n > 1 else ''}{f' [{a}]' if a else ''}{f' {text!r}' if text else ''}")
        if len(lines) >= max_lines:
            lines.append("   …")
            break
    return lines


def find_groups(root) -> list[dict]:
    groups: dict[str, dict] = {}
    for parent in root.iter():
        if not isinstance(parent.tag, str) or parent.tag in SKIP:
            continue
        kids = _elements(parent)
        if len(kids) < 3:
            continue
        for s, n in Counter(sig(k) for k in kids).items():
            if n < 3:
                continue
            members = [k for k in kids if sig(k) == s]
            avg = sum(len(_text(m, 10_000)) for m in members) / n
            if avg < 3:
                continue
            leaves = sum(1 for d in members[0].iter() if isinstance(d.tag, str) and d.tag not in SKIP and (d.get("href") or d.get("src") or (d.text or "").strip()))
            score = n * min(avg, 300) ** 0.5 * (1 + min(leaves, 8))
            if _in_chrome(members[0]) or parent.tag in CHROME_TAGS:
                score *= 0.15
            if leaves <= 1:
                score *= 0.5
            sel, generated = _item_selector(root, parent, s, n, members[0])
            g = groups.get(sel)
            if g is None or score > g["score"]:
                groups[sel] = {"selector": sel, "score": score, "first": members[0], "local": n, "generated": generated,
                               "has_links": bool(members[0].xpath(".//a[@href]")) or members[0].tag == "a"}
    out = sorted(groups.values(), key=lambda g: -g["score"])
    for g in out:
        g["count"] = _count(root, g["selector"])
    return out


def find_pagination(root) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for a in root.iter("a"):
        href = a.get("href") or ""
        if not href or href.startswith(("javascript:", "#")):
            continue
        rel = (a.get("rel") or "").lower()
        label = _text(a, 40) or (a.get("aria-label") or a.get("title") or "")
        marks = " ".join([a.get("class") or "", a.get("id") or "", (a.getparent().get("class") or "") if a.getparent() is not None else ""])
        if "prev" in marks.lower() or "prev" in label.lower():
            continue
        if "next" in rel or NEXT_WORDS.match(label.strip()) or re.search(r"\bnext\b", marks, re.I):
            if _classes(a):
                sel = sig(a)
            elif a.getparent() is not None and _classes(a.getparent()):
                sel = f"{sig(a.getparent())} > a"
            elif "next" in rel:
                sel = 'a[rel~="next"]'
            else:
                sel = f"a (tekst {label!r})"
            if all(sel != s for s, _ in found):
                found.append((sel, href))
        if len(found) >= 3:
            break
    numbered = [a.get("href") for a in root.iter("a") if _text(a, 5) in ("2", "3") and a.get("href")]
    if numbered and not found:
        found.append(("(paginacja numeryczna, brak linku 'dalej')", " , ".join(numbered[:2])))
    return found


def page_outline(page: Any, url: str, status: int, fetcher: str, css_selector: str | None = None,
                 max_chars: int = 4000) -> str:
    try:
        root = lhtml.fromstring(page.html_content)
    except (ParserError, ValueError):
        return f"URL {url} | status {status} | pusta lub nieczytelna odpowiedź."
    title = _short(" ".join(root.xpath("//title//text()")), 80)
    head = [f"URL {url} | status {status} | fetcher {fetcher} | tytuł: {title or '-'}"]

    if css_selector:
        try:
            els = root.cssselect(css_selector)
        except Exception as e:
            return "\n".join(head + [f"Nieprawidłowy css_selector: {e}"])
        if not els:
            return "\n".join(head + [f"css_selector {css_selector!r}: brak dopasowań."])
        body = [f"css_selector {css_selector!r}: {len(els)} dopasowań, zarys pierwszego:"] + _outline(els[0], 40)
        return _cap("\n".join(head + body), max_chars)

    body_text = " ".join(" ".join(root.xpath("//body//text()[not(ancestor::script) and not(ancestor::style)]")).split())
    if len(body_text) < 300 and len(root.xpath("//script")) > 3:
        head.append("Uwaga: prawie brak tekstu, a dużo skryptów; strona pewnie renderuje się w JS: użyj fetcher=\"browser\".")
    if status >= 400:
        head.append(f"Uwaga: status {status}; strona mogła zablokować zapytanie.")

    groups = find_groups(root)
    lines = head + ["Powtarzające się bloki (kandydaci na item_selector, selektory pól względem bloku):"]
    if not groups:
        lines.append("  (brak; podaj css_selector obszaru, który cię interesuje)")
    for i, g in enumerate(groups[:5], 1):
        note = "  (klasa generowana, może się zmienić)" if g["generated"] else ""
        lines.append(f"{i}. {g['selector']}  ×{g['count']}{note}")
        if i <= 3:
            lines += _outline(g["first"], 14)
    if groups and not groups[0]["has_links"]:
        lines.append(f"Bloki nr 1 nie mają linków: szczegóły mogą otwierać się po kliknięciu. Sprawdź: inspect_page(url, "
                     f"fetcher=\"browser\", click=\"{groups[0]['selector']}\", css_selector=\"[role=dialog]\"), potem recipe.detail.")
    pages = find_pagination(root)
    lines.append("Następna strona (kandydaci na next_page_selector): " + ("; ".join(f"{s} → {h}" for s, h in pages) if pages else "nie znaleziono"))
    if not groups:
        return _cap("\n".join(lines), max_chars)
    draft = "Szkic przepisu (sprawdź test_recipe, popraw nazwy pól i usuń zbędne):\n" + json.dumps(
        draft_recipe(groups[0], pages, url, fetcher), ensure_ascii=False, separators=(",", ":"))
    return _cap("\n".join(lines), max(300, max_chars - len(draft) - 1)) + "\n" + draft


PRICE = re.compile(r"(\d[\d\s.,]*\s?(zł|pln|€|eur|\$|usd|£|gbp|chf|kč)\b|(€|\$|£)\s?\d)", re.I)
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


def draft_recipe(group: dict, pages: list[tuple[str, str]], url: str, fetcher: str, max_fields: int = 6) -> dict:
    """A first recipe guessed from the best block: title, url, price, image, then other texts."""
    member = group["first"]
    fields: dict[str, str] = {}
    texts = 0
    for d in member.iter():
        if len(fields) >= max_fields:
            break
        if not isinstance(d.tag, str) or d.tag in SKIP:
            continue
        rel = "" if d is member else _relative(member, d)
        if " ×" in rel:
            continue
        has_child_text = any(isinstance(c.tag, str) and c.tag not in SKIP and _text(c) for c in d)
        text = "" if has_child_text else _text(d)
        if "url" not in fields and d.get("href") and not d.get("href", "").startswith(("#", "javascript:")):
            fields["url"] = f"{rel}@href"
            if "title" not in fields and d.get("title"):
                fields["title"] = f"{rel}@title"
                continue
        if "image" not in fields and d.tag == "img" and d.get("src"):
            fields["image"] = f"{rel}@src"
            continue
        if not text or d is member:
            continue
        if "title" not in fields and (d.tag in HEADINGS or (d.tag == "a" and len(text) > 3)):
            fields["title"] = rel
        elif "price" not in fields and PRICE.search(text):
            fields["price"] = rel
        elif rel not in fields.values():
            texts += 1
            fields[f"text{texts}"] = rel
    draft: dict = {"start_url": url, "fetcher": fetcher, "item_selector": group["selector"], "fields": fields}
    css_pages = [s for s, _ in pages if not s.startswith("(") and "(tekst" not in s]
    if css_pages:
        draft["next_page_selector"] = css_pages[0]
    if "url" in fields:
        draft["dedupe_key"] = "url"
    return draft


def _cap(text: str, max_chars: int) -> str:
    return text if len(text) <= max_chars else text[: max_chars - 40].rsplit("\n", 1)[0] + "\n… (ucięto, zawęź css_selector)"
