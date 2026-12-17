"""Recipes: the selectors an AI works out once, stored as JSON and run later without AI."""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,60}$")
FETCHERS = ("http", "browser")

# Options passed through to Scrapling, per fetcher. Callables, file paths and other risky knobs are left out.
HTTP_SESSION_OPTIONS = {
    "impersonate", "stealthy_headers", "proxy", "proxy_auth", "timeout", "headers", "retries", "retry_delay",
    "follow_redirects", "max_redirects", "verify", "http3",
}
HTTP_REQUEST_OPTIONS = {"params", "cookies", "auth"}
BROWSER_OPTIONS = {
    "headless", "disable_resources", "network_idle", "load_dom", "pierce_shadow", "wait_selector",
    "wait_selector_state", "cookies", "google_search", "wait", "timezone_id", "proxy", "extra_headers", "timeout",
    "locale", "useragent", "blocked_domains", "block_ads", "retries", "retry_delay", "dns_over_https",
    "solve_cloudflare", "hide_canvas", "block_webrtc", "allow_webgl", "additional_args",
}
ALLOWED_OPTIONS = {"http": HTTP_SESSION_OPTIONS | HTTP_REQUEST_OPTIONS, "browser": BROWSER_OPTIONS}

TEXT = "text"


class RecipeError(ValueError):
    pass


@dataclass
class FieldSpec:
    selector: str  # CSS relative to the item; "" means the item element itself
    attr: str = TEXT  # "text", "html" or an attribute name such as "href"
    absolute: bool = False  # resolve a relative URL against the page URL
    all: bool = False  # join every match with " | " instead of taking the first
    regex: str | None = None  # keep group 1 (or the whole match) of the first match

    def to_dict(self) -> dict:
        d = {"selector": self.selector}
        if self.attr != TEXT:
            d["attr"] = self.attr
        for k in ("absolute", "all"):
            if getattr(self, k):
                d[k] = True
        if self.regex:
            d["regex"] = self.regex
        return d


@dataclass
class DetailSpec:
    """Browser only: click every item, read fields from the window/panel that opens, close it."""
    container: str  # CSS of the window that appears after the click, e.g. "[role=dialog]"
    fields: dict[str, FieldSpec]
    click: str = ""  # CSS inside the item to click; "" clicks the item itself
    close: str = "Escape"  # "Escape" or CSS of the close button
    wait_ms: int = 300  # pause after the window appears (content still loading)
    timeout_ms: int = 5000

    def to_dict(self) -> dict:
        d = {"container": self.container, "fields": {k: v.to_dict() for k, v in self.fields.items()}}
        for k, default in (("click", ""), ("close", "Escape"), ("wait_ms", 300), ("timeout_ms", 5000)):
            if getattr(self, k) != default:
                d[k] = getattr(self, k)
        return d


@dataclass
class LoadMoreSpec:
    """Browser only: lists that grow on scroll or after clicking "show more"."""
    mode: str = "scroll"  # "scroll" or "button"
    button: str = ""  # CSS of the "show more" button (mode=button)
    max_rounds: int = 30  # most scrolls/clicks
    wait_ms: int = 1000  # pause after each round for new items to load

    def to_dict(self) -> dict:
        d = {"mode": self.mode}
        if self.button:
            d["button"] = self.button
        for k, default in (("max_rounds", 30), ("wait_ms", 1000)):
            if getattr(self, k) != default:
                d[k] = getattr(self, k)
        return d


@dataclass
class DetailPageSpec:
    """Item links to its own page (another URL): fetch it and read more fields there."""
    url_field: str  # name of an item field holding the link (absolute URL)
    fields: dict[str, FieldSpec]  # selectors relative to the whole detail page

    def to_dict(self) -> dict:
        return {"url_field": self.url_field, "fields": {k: v.to_dict() for k, v in self.fields.items()}}


@dataclass
class Recipe:
    start_urls: list[str]
    item_selector: str
    fields: dict[str, FieldSpec]
    next_page_selector: str | None = None
    fetcher: str = "http"
    fetch_options: dict[str, Any] = field(default_factory=dict)
    max_pages: int = 20
    delay_s: float = 1.0
    dedupe_key: str | None = None
    description: str = ""
    match: list[str] = field(default_factory=list)  # extra URL prefixes this recipe applies to
    detail: DetailSpec | None = None
    max_items: int | None = None
    load_more: LoadMoreSpec | None = None
    detail_page: DetailPageSpec | None = None
    only_new: bool = False  # skip records whose dedupe_key is in an earlier CSV of this recipe

    @property
    def extra_fields(self) -> dict[str, FieldSpec]:
        return {**(self.detail.fields if self.detail else {}), **(self.detail_page.fields if self.detail_page else {})}

    @property
    def columns(self) -> list[str]:
        return list(self.fields) + list(self.extra_fields)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["fields"] = {k: v.to_dict() for k, v in self.fields.items()}
        for k in ("detail", "load_more", "detail_page"):
            d[k] = getattr(self, k).to_dict() if getattr(self, k) else None
        return {k: v for k, v in d.items() if v not in (None, "", [], {}, False)}


def _parse_field(name: str, spec: Any) -> FieldSpec:
    """A field is a dict, or shorthand: "h3 a" (text), "h3 a@href" (attribute), "@href" (attribute of the item)."""
    if isinstance(spec, str):
        sel, sep, attr = spec.rpartition("@") if "@" in spec else (spec, "", "")
        if sep and re.fullmatch(r"[A-Za-z_:][-A-Za-z0-9_:.]*", attr):
            return FieldSpec(sel.strip(), attr, absolute=attr in ("href", "src"))
        return FieldSpec(spec.strip())
    if not isinstance(spec, dict) or not isinstance(spec.get("selector", ""), str):
        raise RecipeError(f"Pole „{name}”: oczekiwano tekstu (selektor) albo obiektu {{selector, attr?, absolute?, all?, regex?}}.")
    unknown = set(spec) - {"selector", "attr", "absolute", "all", "regex"}
    if unknown:
        raise RecipeError(f"Pole „{name}”: nieznane klucze {sorted(unknown)}.")
    f = FieldSpec(
        selector=spec.get("selector", "").strip(),
        attr=str(spec.get("attr") or TEXT),
        absolute=bool(spec.get("absolute", False)),
        all=bool(spec.get("all", False)),
        regex=spec.get("regex") or None,
    )
    if f.regex:
        try:
            re.compile(f.regex)
        except re.error as e:
            raise RecipeError(f"Pole „{name}”: nieprawidłowy regex ({e}).") from None
    return f


def _check_url(url: Any) -> str:
    if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).netloc:
        raise RecipeError(f"Nieprawidłowy adres: {url!r} (oczekiwano http:// lub https://).")
    return url


def parse_recipe(data: Any) -> Recipe:
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError as e:
            raise RecipeError(f"Przepis nie jest poprawnym JSON-em: {e}") from None
    if not isinstance(data, dict):
        raise RecipeError("Przepis musi być obiektem JSON.")
    known = {f for f in Recipe.__dataclass_fields__} | {"start_url"}
    unknown = set(data) - known
    if unknown:
        raise RecipeError(f"Nieznane klucze przepisu: {sorted(unknown)}. Dozwolone: {sorted(known)}.")

    starts = data.get("start_urls") or ([data["start_url"]] if data.get("start_url") else [])
    if isinstance(starts, str):
        starts = [starts]
    if not starts:
        raise RecipeError("Brak start_url / start_urls.")
    starts = [_check_url(u) for u in starts]

    item = data.get("item_selector")
    if not isinstance(item, str) or not item.strip():
        raise RecipeError("Brak item_selector (selektor CSS powtarzającego się elementu, np. 'article.product').")
    raw_fields = data.get("fields")
    if not isinstance(raw_fields, dict) or not raw_fields:
        raise RecipeError("Brak fields, np. {\"title\": \"h3 a@title\", \"price\": \".price\"}.")
    fields = {str(k): _parse_field(str(k), v) for k, v in raw_fields.items()}

    fetcher = data.get("fetcher", "http")
    if fetcher not in FETCHERS:
        raise RecipeError(f"fetcher musi być jednym z {FETCHERS} (http = szybkie zapytania z podszywaniem się pod przeglądarkę, browser = Chromium w trybie stealth).")
    options = data.get("fetch_options") or {}
    if not isinstance(options, dict):
        raise RecipeError("fetch_options musi być obiektem.")
    bad = set(options) - ALLOWED_OPTIONS[fetcher]
    if bad:
        raise RecipeError(f"Niedozwolone fetch_options dla fetcher={fetcher}: {sorted(bad)}. Dozwolone: {sorted(ALLOWED_OPTIONS[fetcher])}.")

    detail = _parse_detail(data.get("detail"), fetcher, fields)
    load_more = _parse_load_more(data.get("load_more"), fetcher)
    detail_page = _parse_detail_page(data.get("detail_page"), fields)
    if detail and detail_page:
        raise RecipeError("Użyj detail (okienko po kliknięciu) albo detail_page (osobny adres), nie obu naraz.")
    extra = {**(detail.fields if detail else {}), **(detail_page.fields if detail_page else {})}
    dedupe = data.get("dedupe_key") or None
    if dedupe and dedupe not in fields and dedupe not in extra:
        raise RecipeError(f"dedupe_key „{dedupe}” musi być nazwą jednego z pól.")
    only_new = bool(data.get("only_new", False))
    if only_new and not dedupe:
        raise RecipeError("only_new wymaga dedupe_key (pole, po którym rozpoznać rekord, np. \"url\").")
    try:
        max_pages = int(data.get("max_pages", 20))
        delay = float(data.get("delay_s", 1.0))
        max_items = int(data["max_items"]) if data.get("max_items") else None
    except (TypeError, ValueError):
        raise RecipeError("max_pages musi być liczbą całkowitą, a delay_s liczbą.") from None
    if max_pages < 1:
        raise RecipeError("max_pages musi być >= 1.")
    if max_items is not None and max_items < 1:
        raise RecipeError("max_items musi być >= 1.")
    nxt = data.get("next_page_selector") or None
    match = data.get("match") or []
    if isinstance(match, str):
        match = [match]
    return Recipe(
        start_urls=starts, item_selector=item.strip(), fields=fields, next_page_selector=nxt, fetcher=fetcher,
        fetch_options=options, max_pages=max_pages, delay_s=delay, dedupe_key=dedupe,
        description=str(data.get("description", "")), match=[_check_url(m) for m in match],
        detail=detail, max_items=max_items, load_more=load_more, detail_page=detail_page, only_new=only_new,
    )


def _parse_load_more(raw: Any, fetcher: str) -> LoadMoreSpec | None:
    if not raw:
        return None
    if fetcher != "browser":
        raise RecipeError("load_more (przewijanie / „Pokaż więcej”) działa tylko z fetcher=\"browser\".")
    if raw in ("scroll", True):
        raw = {"mode": "scroll"}
    if not isinstance(raw, dict):
        raise RecipeError("load_more musi być obiektem {mode: scroll|button, button?, max_rounds?, wait_ms?}.")
    unknown = set(raw) - {"mode", "button", "max_rounds", "wait_ms"}
    if unknown:
        raise RecipeError(f"load_more: nieznane klucze {sorted(unknown)}.")
    button = str(raw.get("button") or "").strip()
    mode = raw.get("mode") or ("button" if button else "scroll")
    if mode not in ("scroll", "button"):
        raise RecipeError("load_more.mode: \"scroll\" (lista rośnie przy przewijaniu) albo \"button\" (przycisk „Pokaż więcej”).")
    if mode == "button" and not button:
        raise RecipeError("load_more.button: podaj selektor CSS przycisku „Pokaż więcej”.")
    try:
        rounds, wait_ms = int(raw.get("max_rounds", 30)), int(raw.get("wait_ms", 1000))
    except (TypeError, ValueError):
        raise RecipeError("load_more.max_rounds i load_more.wait_ms muszą być liczbami.") from None
    return LoadMoreSpec(mode, button, min(max(1, rounds), 500), min(max(100, wait_ms), 30000))


def _parse_detail_page(raw: Any, item_fields: dict) -> DetailPageSpec | None:
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise RecipeError("detail_page musi być obiektem {url_field, fields}.")
    unknown = set(raw) - {"url_field", "fields"}
    if unknown:
        raise RecipeError(f"detail_page: nieznane klucze {sorted(unknown)}.")
    url_field = raw.get("url_field")
    if url_field not in item_fields:
        raise RecipeError(f"detail_page.url_field musi być nazwą pola z fields, które zawiera link (np. \"url\": \"a@href\"); jest {url_field!r}.")
    fields = raw.get("fields")
    if not isinstance(fields, dict) or not fields:
        raise RecipeError("detail_page.fields: podaj pola do odczytania z podstrony, np. {\"opis\": \".description\"}.")
    parsed = {str(k): _parse_field(str(k), v) for k, v in fields.items()}
    clash = set(parsed) & set(item_fields)
    if clash:
        raise RecipeError(f"detail_page.fields i fields mają te same nazwy: {sorted(clash)}.")
    return DetailPageSpec(url_field, parsed)


def _parse_detail(raw: Any, fetcher: str, item_fields: dict) -> DetailSpec | None:
    if not raw:
        return None
    if fetcher != "browser":
        raise RecipeError("detail (klikanie w elementy) działa tylko z fetcher=\"browser\".")
    if not isinstance(raw, dict):
        raise RecipeError("detail musi być obiektem {container, fields, click?, close?, wait_ms?, timeout_ms?}.")
    unknown = set(raw) - {"container", "fields", "click", "close", "wait_ms", "timeout_ms"}
    if unknown:
        raise RecipeError(f"detail: nieznane klucze {sorted(unknown)}.")
    container = raw.get("container")
    if not isinstance(container, str) or not container.strip():
        raise RecipeError("detail.container: podaj selektor CSS okienka, które pojawia się po kliknięciu, np. \"[role=dialog]\".")
    fields = raw.get("fields")
    if not isinstance(fields, dict) or not fields:
        raise RecipeError("detail.fields: podaj pola do odczytania z okienka, np. {\"url\": \"a[href^=http]@href\"}.")
    parsed = {str(k): _parse_field(str(k), v) for k, v in fields.items()}
    clash = set(parsed) & set(item_fields)
    if clash:
        raise RecipeError(f"detail.fields i fields mają te same nazwy: {sorted(clash)}.")
    try:
        wait_ms, timeout_ms = int(raw.get("wait_ms", 300)), int(raw.get("timeout_ms", 5000))
    except (TypeError, ValueError):
        raise RecipeError("detail.wait_ms i detail.timeout_ms muszą być liczbami (ms).") from None
    return DetailSpec(container.strip(), parsed, str(raw.get("click") or "").strip(),
                      str(raw.get("close") or "Escape").strip(), max(0, wait_ms), max(500, timeout_ms))


def check_name(name: str) -> str:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise RecipeError(f"Nieprawidłowa nazwa przepisu {name!r}: dozwolone [a-z0-9_-], 2–61 znaków, np. 'books-toscrape-lista'.")
    return name


def _host(url: str) -> str:
    h = urlsplit(url).netloc.lower().split("@")[-1].split(":")[0]
    return h[4:] if h.startswith("www.") else h


def _segments(url: str) -> list[str]:
    return [s for s in urlsplit(url).path.split("/") if s]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class RecipeStore:
    """One JSON file per recipe: {"recipe": {...}, "meta": {created, updated, last_run}}."""

    def __init__(self, directory: Path):
        self.dir = directory

    def _path(self, name: str) -> Path:
        return self.dir / f"{check_name(name)}.json"

    def _read(self, name: str) -> dict:
        p = self._path(name)
        if not p.is_file():
            raise RecipeError(f"Nie ma przepisu „{name}”. Sprawdź list_recipes albo find_recipe.")
        return json.loads(p.read_text(encoding="utf-8"))

    def _write(self, name: str, doc: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        p = self._path(name)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)

    def save(self, name: str, recipe: Recipe, overwrite: bool = False) -> None:
        p = self._path(name)
        meta = {"created": _now()}
        if p.is_file():
            if not overwrite:
                raise RecipeError(f"Przepis „{name}” już istnieje. Użyj overwrite=true, żeby go zastąpić.")
            meta = self._read(name).get("meta", meta)
        meta["updated"] = _now()
        self._write(name, {"recipe": recipe.to_dict(), "meta": meta})

    def get(self, name: str) -> Recipe:
        return parse_recipe(self._read(name)["recipe"])

    def set_last_run(self, name: str, last_run: dict) -> None:
        doc = self._read(name)
        doc.setdefault("meta", {})["last_run"] = last_run
        self._write(name, doc)

    def names(self) -> list[str]:
        if not self.dir.is_dir():
            return []
        return sorted(p.stem for p in self.dir.glob("*.json") if NAME_RE.match(p.stem))

    def summary(self, name: str) -> dict:
        doc = self._read(name)
        r, meta = doc["recipe"], doc.get("meta", {})
        out = {"name": name, "description": r.get("description", ""), "start_urls": r.get("start_urls", []),
               "fields": list(r.get("fields", {})) + list((r.get("detail") or {}).get("fields", {}))
               + list((r.get("detail_page") or {}).get("fields", {})),
               "fetcher": r.get("fetcher", "http")}
        lr = meta.get("last_run")
        if lr:
            out["last_run"] = {k: lr[k] for k in ("finished", "status", "items", "file", "warnings") if lr.get(k)}
        return out

    def find(self, url: str, limit: int = 3) -> list[dict]:
        """Recipes for the same host, best path match first."""
        _check_url(url)
        host, segs = _host(url), _segments(url)
        scored = []
        for name in self.names():
            try:
                r = self._read(name)["recipe"]
            except (OSError, ValueError, KeyError):
                continue
            best = -1
            for u in [*r.get("start_urls", []), *r.get("match", [])]:
                if _host(u) != host:
                    continue
                common = 0
                for a, b in zip(_segments(u), segs):
                    if a != b:
                        break
                    common += 1
                best = max(best, common)
            if best >= 0:
                scored.append((best, name))
        scored.sort(key=lambda t: (-t[0], t[1]))
        return [{**self.summary(n), "path_match": s} for s, n in scored[:limit]]
