import csv
import json

import anyio
import pytest
from scrapling import Selector

from cheap_scrapling.extract import extract_items, next_page_url
from cheap_scrapling.recipes import RecipeError, RecipeStore, parse_recipe
from cheap_scrapling.runner import JobManager
from cheap_scrapling.skeleton import page_outline
from tests.conftest import RECIPE, page


def recipe_for(site, **extra):
    return {**RECIPE, "start_url": f"{site}/page-1.html", **extra}


# --- recipes -----------------------------------------------------------------------------------

def test_field_shorthand():
    r = parse_recipe({"start_url": "https://a.pl/x", "item_selector": "li", "fields": {"t": "h3 a@title", "u": "a@href", "s": ".p", "id": "@data-id"}})
    f = r.fields
    assert (f["t"].selector, f["t"].attr, f["t"].absolute) == ("h3 a", "title", False)
    assert (f["u"].attr, f["u"].absolute) == ("href", True)
    assert (f["s"].selector, f["s"].attr) == (".p", "text")
    assert (f["id"].selector, f["id"].attr) == ("", "data-id")


@pytest.mark.parametrize("bad, msg", [
    ({"item_selector": "li", "fields": {"a": "b"}}, "start_url"),
    ({"start_url": "ftp://x", "item_selector": "li", "fields": {"a": "b"}}, "Nieprawidłowy adres"),
    ({"start_url": "https://a.pl", "fields": {"a": "b"}}, "item_selector"),
    ({"start_url": "https://a.pl", "item_selector": "li", "fields": {}}, "fields"),
    ({"start_url": "https://a.pl", "item_selector": "li", "fields": {"a": "b"}, "fetcher": "curl"}, "fetcher"),
    ({"start_url": "https://a.pl", "item_selector": "li", "fields": {"a": "b"}, "fetch_options": {"page_action": "x"}}, "Niedozwolone"),
    ({"start_url": "https://a.pl", "item_selector": "li", "fields": {"a": "b"}, "fetcher": "browser", "fetch_options": {"impersonate": "chrome"}}, "Niedozwolone"),
    ({"start_url": "https://a.pl", "item_selector": "li", "fields": {"a": "b"}, "dedupe_key": "zz"}, "dedupe_key"),
    ({"start_url": "https://a.pl", "item_selector": "li", "fields": {"a": "b"}, "oops": 1}, "Nieznane klucze"),
])
def test_recipe_validation(bad, msg):
    with pytest.raises(RecipeError, match=msg):
        parse_recipe(bad)


def test_store_roundtrip_and_find(tmp_path):
    store = RecipeStore(tmp_path)
    store.save("shop-list", parse_recipe({**RECIPE, "start_url": "https://www.shop.pl/kategoria/ksiazki/page-1.html"}))
    store.save("shop-other", parse_recipe({**RECIPE, "start_url": "https://shop.pl/promocje/"}))
    store.save("elsewhere", parse_recipe({**RECIPE, "start_url": "https://inny.pl/kategoria/ksiazki/"}))
    with pytest.raises(RecipeError, match="już istnieje"):
        store.save("shop-list", parse_recipe({**RECIPE, "start_url": "https://shop.pl/"}))
    assert store.get("shop-list").fields["title"].attr == "title"
    found = store.find("https://shop.pl/kategoria/ksiazki/page-7.html")
    assert [f["name"] for f in found] == ["shop-list", "shop-other"]
    assert store.find("https://nic.pl/") == []
    with pytest.raises(RecipeError):
        store.save("../zle", parse_recipe({**RECIPE, "start_url": "https://shop.pl/"}))


# --- extraction and outline (no network) -------------------------------------------------------

def test_extract_and_next():
    sel = Selector(page(1, [1, 2], False), url="https://shop.pl/kat/page-1.html")
    rows = extract_items(sel, parse_recipe({**RECIPE, "start_url": "https://shop.pl/kat/page-1.html"}))
    assert rows == [{"title": "Książka numer 1", "url": "https://shop.pl/p/1.html", "price": "11,99"},
                    {"title": "Książka numer 2", "url": "https://shop.pl/p/2.html", "price": "12,99"}]
    assert next_page_url(sel, "li.next a") == "https://shop.pl/kat/page-2.html"
    assert next_page_url(sel, ".nope") is None


def test_outline_finds_products_not_menu():
    sel = Selector(page(1, list(range(1, 6)), False), url="https://shop.pl/kat/page-1.html")
    text = page_outline(sel, "https://shop.pl/kat/page-1.html", 200, "http")
    blocks = [l for l in text.splitlines() if l[:2] in ("1.", "2.", "3.")]
    assert blocks[0].startswith("1. article.product.card") and "×5" in blocks[0], text
    assert 'a [href="/p/1.html" title="Książka numer 1"]' in text and "p.price '11,99 zł'" in text
    assert "li.next > a → page-2.html" in text
    assert len(text) < 2500


def test_outline_zoom_and_cap():
    sel = Selector(page(1, list(range(1, 40)), False), url="https://shop.pl/")
    zoom = page_outline(sel, "https://shop.pl/", 200, "http", css_selector="ol.row")
    assert "1 dopasowań" in zoom
    assert len(page_outline(sel, "https://shop.pl/", 200, "http", max_chars=600)) <= 600


# --- full runs against a local HTTP server -----------------------------------------------------

def test_run_writes_csv(site, settings):
    store = RecipeStore(settings.recipes_dir)
    store.save("shop", parse_recipe(recipe_for(site)))
    jobs = JobManager(settings, store)
    job = jobs.wait(jobs.start("shop")["job_id"])
    assert job["status"] == "done", job
    assert (job["pages"], job["items"], job["duplicates_skipped"]) == (3, 12, 1)
    assert job["file"].startswith("/home/ubuntu/shared/scraping/output/shop/")
    out = settings.output_dir / "shop" / "latest.csv"
    rows = list(csv.DictReader(out.open(encoding="utf-8-sig")))
    assert len(rows) == 12 and rows[0]["title"] == "Książka numer 1" and rows[-1]["_source_url"].endswith("page-3.html")
    assert store.summary("shop")["last_run"]["items"] == 12


def test_run_limits_and_warnings(site, settings):
    store = RecipeStore(settings.recipes_dir)
    store.save("shop", parse_recipe(recipe_for(site, fields={**RECIPE["fields"], "rating": ".stars"})))
    jobs = JobManager(settings, store)
    job = jobs.wait(jobs.start("shop", max_pages=2)["job_id"])
    assert job["status"] == "done" and job["pages"] == 2
    assert any("max_pages=2" in w for w in job["warnings"])
    assert any("„rating” puste w 100%" in w for w in job["warnings"])


def test_run_fails_clearly_when_selector_breaks(site, settings):
    store = RecipeStore(settings.recipes_dir)
    store.save("broken", parse_recipe(recipe_for(site, item_selector="div.gone")))
    jobs = JobManager(settings, store)
    job = jobs.wait(jobs.start("broken")["job_id"])
    assert job["status"] == "failed" and "nieaktualny" in job["error"]
    assert jobs.status(job["job_id"])["status"] == "failed"


def test_restart_marks_unfinished_jobs(settings):
    from cheap_scrapling.runner import JobManager as JM

    settings.jobs_dir.mkdir(parents=True)
    (settings.jobs_dir / "20260101-000000-abcdef.json").write_text(json.dumps({"job_id": "20260101-000000-abcdef", "status": "running"}))
    st = JM(settings, RecipeStore(settings.recipes_dir)).status("20260101-000000-abcdef")
    assert st["status"] == "failed" and "restartem" in st["error"]


# --- MCP tools ---------------------------------------------------------------------------------

def call(server, tool, **args):
    async def go():
        res = await server.call_tool(tool, args)
        content = res[0] if isinstance(res, tuple) else res
        content = getattr(content, "content", content)
        return content[0].text
    return anyio.run(go)


def test_tools_end_to_end(site, settings):
    from cheap_scrapling.server import build_server

    srv = build_server(settings)
    assert "Brak przepisu" in call(srv, "find_recipe", url=f"{site}/page-1.html")
    outline = call(srv, "inspect_page", url=f"{site}/page-1.html")
    assert "article.product.card" in outline and "li.next > a" in outline
    tested = json.loads(call(srv, "test_recipe", recipe=recipe_for(site)))
    assert tested["items_on_page"] == 5 and tested["next_page"].endswith("page-2.html") and len(tested["sample"]) == 3
    assert "Błąd" in call(srv, "save_recipe", name="Zła Nazwa", recipe=recipe_for(site))
    assert "Zapisano" in call(srv, "save_recipe", name="shop", recipe=recipe_for(site))
    assert json.loads(call(srv, "find_recipe", url=f"{site}/page-9.html"))[0]["name"] == "shop"
    job_id = json.loads(call(srv, "run_recipe", name="shop"))["job_id"]
    st = json.loads(call(srv, "job_status", job_id=job_id, wait_s=30))  # waits server-side, no polling
    assert st["status"] == "done" and st["items"] == 12
    assert "csv_path" not in st and st["file"].startswith("/home/ubuntu/shared/scraping/output/shop/")
    assert [r["title"] for r in st["sample"]] == ["Książka numer 1", "Książka numer 2", "Książka numer 3"]
    page = json.loads(call(srv, "preview_results", name="shop", offset=5, rows=5))
    assert page["total_rows"] == 12 and [r["title"] for r in page["rows"]] == [f"Książka numer {i}" for i in range(6, 11)]
    assert page["file"] == "/home/ubuntu/shared/scraping/output/shop/latest.csv" and "_source_url" not in page["rows"][0]
    assert "Błąd" in call(srv, "preview_results", name="shop", run="../x.csv")
    assert "nie był jeszcze uruchamiany" in call(srv, "preview_results", name="nowy")
    assert json.loads(call(srv, "list_recipes"))[0]["last_run"]["items"] == 12
    assert "Błąd" in call(srv, "run_recipe", name="nie-ma")
