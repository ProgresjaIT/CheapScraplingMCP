"""Draft recipes, diagnostics, only_new, detail pages, infinite scroll and "show more"."""

import csv
import json
import os
import shutil

import pytest

from cheap_scrapling.recipes import RecipeError, RecipeStore, parse_recipe
from cheap_scrapling.runner import JobManager
from tests.conftest import RECIPE
from tests.test_core import call

CHROME = shutil.which("google-chrome") or shutil.which("chrome")
needs_chrome = pytest.mark.skipif(not CHROME or os.environ.get("SKIP_BROWSER_TESTS"), reason="needs a local Chrome")


def recipe_for(site, **extra):
    return {**RECIPE, "start_url": f"{site}/page-1.html", **extra}


def rows_of(settings, name):
    return list(csv.DictReader((settings.output_dir / name / "latest.csv").open(encoding="utf-8-sig")))


def run(settings, store, name, **kw):
    jobs = JobManager(settings, store)
    return jobs.wait(jobs.start(name, **kw)["job_id"], timeout=120)


@pytest.fixture
def chrome(monkeypatch):
    from cheap_scrapling import fetch

    monkeypatch.setattr(fetch, "BROWSER_DEFAULTS", {**fetch.BROWSER_DEFAULTS, "real_chrome": True})


# --- faster recipe building ----------------------------------------------------------------------

def test_inspect_draft_works_as_is(site, settings):
    from cheap_scrapling.server import build_server

    srv = build_server(settings)
    outline = call(srv, "inspect_page", url=f"{site}/page-1.html")
    draft = json.loads(outline.split("Szkic przepisu", 1)[1].split("\n", 1)[1])
    assert draft["item_selector"] == "article.product.card" and draft["next_page_selector"] == "li.next > a"
    assert draft["fields"]["url"] == "a@href" and draft["fields"]["price"] == "p.price" and draft["dedupe_key"] == "url"
    tested = json.loads(call(srv, "test_recipe", recipe=draft))
    assert tested["items_on_page"] == 5 and "problems" not in tested, tested
    assert tested["sample"][0]["url"].endswith("/p/1.html")


def test_diagnostics_name_the_broken_selector(site, settings):
    from cheap_scrapling.server import build_server

    srv = build_server(settings)
    bad = recipe_for(site, fields={"title": ".nope", "label": "h3 a@data-x", "price": ".price"}, dedupe_key=None)
    out = json.loads(call(srv, "test_recipe", recipe=bad))
    problems = " ".join(out["problems"])
    assert "„title”: selektor '.nope' nie pasuje w żadnym z 5" in problems
    assert "„label”: selektor 'h3 a' pasuje w 5/5, ale wartość pusta: atrybut 'data-x'" in problems
    assert "price" not in problems
    assert any(line.startswith("a [href=") for line in out["item_outline"]), out

    missing = json.loads(call(srv, "test_recipe", recipe=recipe_for(site, item_selector="div.gone")))
    assert "nie znalazł żadnego elementu. Kandydaci: article.product.card (×5)" in missing["problems"][0]


# --- only_new ------------------------------------------------------------------------------------

def test_only_new_keeps_only_unseen_records(site, settings):
    store = RecipeStore(settings.recipes_dir)
    store.save("shop", parse_recipe(recipe_for(site)))
    first = run(settings, store, "shop", max_pages=1)
    assert first["items"] == 5
    second = run(settings, store, "shop", only_new=True)
    assert (second["items"], second["known_skipped"], second["duplicates_skipped"]) == (7, 5, 1), second
    assert [r["title"] for r in rows_of(settings, "shop")][:2] == ["Książka numer 6", "Książka numer 7"]
    third = run(settings, store, "shop", only_new=True)  # 12 known records, one of them listed twice
    assert third["status"] == "done" and third["items"] == 0 and third["known_skipped"] == 13, (third["items"], third.get("known_skipped"), third.get("duplicates_skipped"))
    assert rows_of(settings, "shop") == []


def test_only_new_needs_dedupe_key(site, settings):
    with pytest.raises(RecipeError, match="only_new wymaga dedupe_key"):
        parse_recipe({**recipe_for(site), "dedupe_key": None, "only_new": True})
    store = RecipeStore(settings.recipes_dir)
    store.save("nokey", parse_recipe({**recipe_for(site), "dedupe_key": None}))
    with pytest.raises(RecipeError, match="only_new wymaga dedupe_key"):
        JobManager(settings, store).start("nokey", only_new=True)


# --- detail pages under their own URL ------------------------------------------------------------

def test_detail_page_fields(site, settings):
    store = RecipeStore(settings.recipes_dir)
    store.save("shop", parse_recipe(recipe_for(site, detail_page={"url_field": "url", "fields": {"opis": ".desc", "isbn": ".isbn"}})))
    job = run(settings, store, "shop")
    assert job["status"] == "done" and job["items"] == 12
    rows = rows_of(settings, "shop")
    assert (rows[0]["opis"], rows[0]["isbn"]) == ("Opis książki 1", "978-0001")
    assert rows[-1]["opis"] == "" and any("podstrony dla 1 elementów" in w for w in job["warnings"]), job


def test_detail_page_validation(site):
    with pytest.raises(RecipeError, match="url_field"):
        parse_recipe(recipe_for(site, detail_page={"url_field": "nope", "fields": {"a": "b"}}))
    with pytest.raises(RecipeError, match="nie obu"):
        parse_recipe(recipe_for(site, fetcher="browser", detail={"container": "x", "fields": {"a": "b"}},
                                detail_page={"url_field": "url", "fields": {"c": "d"}}))
    with pytest.raises(RecipeError, match="tylko z fetcher"):
        parse_recipe(recipe_for(site, load_more={"mode": "scroll"}))


def test_detail_page_in_test_recipe(site, settings):
    from cheap_scrapling.server import build_server

    srv = build_server(settings)
    out = json.loads(call(srv, "test_recipe", recipe=recipe_for(site, detail_page={"url_field": "url", "fields": {"opis": ".desc", "zle": ".brak"}})))
    assert out["details_tested_on"] == 3 and out["sample"][2]["opis"] == "Opis książki 3"
    assert any("detail_page.fields „zle”: puste we wszystkich 3" in p for p in out["problems"]), out


# --- browser: infinite scroll, "show more", only_new without re-clicking -------------------------

GROW = {"item_selector": "li.row", "fields": {"name": "a", "url": "a@href"}, "fetcher": "browser", "delay_s": 0,
        "dedupe_key": "url"}


@needs_chrome
@pytest.mark.parametrize("page_name, load_more, expected", [
    ("scroll.html", {"mode": "scroll", "wait_ms": 500}, 20),
    ("button.html", {"mode": "button", "button": "#more", "wait_ms": 500}, 15),
])
def test_load_more(site, settings, chrome, page_name, load_more, expected):
    store = RecipeStore(settings.recipes_dir)
    store.save("lista", parse_recipe({**GROW, "start_url": f"{site}/{page_name}", "load_more": load_more}))
    job = run(settings, store, "lista")
    assert job["status"] == "done" and job["items"] == expected, job
    assert rows_of(settings, "lista")[-1]["name"] == f"Pozycja {expected}"


@needs_chrome
def test_load_more_stops_at_max_items(site, settings, chrome):
    store = RecipeStore(settings.recipes_dir)
    store.save("lista", parse_recipe({**GROW, "start_url": f"{site}/scroll.html", "load_more": {"wait_ms": 500}}))
    job = run(settings, store, "lista", max_items=7)
    assert job["items"] == 7


@needs_chrome
def test_only_new_with_clicks_skips_known_items(site, settings, chrome):
    from tests.test_dynamic import DETAIL_RECIPE

    store = RecipeStore(settings.recipes_dir)
    store.save("katalog", parse_recipe({**DETAIL_RECIPE, "start_url": f"{site}/catalog.html", "dedupe_key": "name",
                                        "fetch_options": {"wait_selector": "h4"}}))
    assert run(settings, store, "katalog", max_items=2)["items"] == 2
    job = run(settings, store, "katalog", max_items=2, only_new=True)
    assert job["status"] == "done" and job["known_skipped"] == 2, job
    assert [(r["name"], r["url"]) for r in rows_of(settings, "katalog")] == [("360 PAY", "https://360pay.pl"), ("Bez strony", "")]


@needs_chrome
def test_clicks_survive_lists_rendered_in_batches(site, settings, chrome):
    """Regression: items rendered after the clicking started, and a batch inserted at the top, used to leave the
    website empty (the browser clicked only what was there, and windows were matched to items by position)."""
    store = RecipeStore(settings.recipes_dir)
    store.save("logos", parse_recipe({
        "start_url": f"{site}/batches.html", "fetcher": "browser", "delay_s": 0, "dedupe_key": "name",
        "item_selector": "img[src^='/assets/exhibitor-logo/']", "fields": {"name": "@alt"},
        "fetch_options": {"wait_selector": "img[src*='/assets/exhibitor-logo/']"},
        "detail": {"container": "[role=dialog]", "fields": {"www": "a[href^=http]@href"}}}))
    first = run(settings, store, "logos", max_items=3)
    assert [(r["name"], r["www"]) for r in rows_of(settings, "logos")] == [
        ("P1", "https://p1.pl"), ("P2", "https://p2.pl"), ("F1", "https://f1.pl")], first
    second = run(settings, store, "logos", max_items=3, only_new=True)
    assert second["known_skipped"] == 3 and not second["warnings"], second
    assert [(r["name"], r["www"]) for r in rows_of(settings, "logos")] == [
        ("F2", "https://f2.pl"), ("F3", "https://f3.pl"), ("F4", "https://f4.pl")]
