"""Pages with generated class names and data that appears only after a click (like catalogue.translogistica.pl)."""

import csv
import os
import shutil

import pytest
from scrapling import Selector

from cheap_scrapling.recipes import RecipeError, RecipeStore, parse_recipe
from cheap_scrapling.runner import JobManager
from cheap_scrapling.skeleton import page_outline
from tests.conftest import CATALOG_STATIC

DETAIL_RECIPE = {
    "fetcher": "browser",
    "item_selector": "div:has(> div.MuiBox-root)",
    "fields": {"name": "h4"},
    "detail": {"container": "[role=dialog]", "fields": {"url": "a[href^=http]@href"}},
    "delay_s": 0,
}


def test_outline_avoids_generated_classes_and_suggests_click():
    text = page_outline(Selector(CATALOG_STATIC, url="https://k.pl/pl"), "https://k.pl/pl", 200, "browser")
    first = next(l for l in text.splitlines() if l.startswith("1."))
    assert first.startswith("1. div:has(> div.MuiBox-root)  ×5"), text
    assert "sc-fbIUUY" not in first
    assert "h4 'Adar'" in text
    assert "nie mają linków" in text and 'click="div:has(> div.MuiBox-root)"' in text


def test_detail_validation():
    base = {"start_url": "https://k.pl/pl", **DETAIL_RECIPE}
    r = parse_recipe(base)
    assert r.columns == ["name", "url"] and r.detail.close == "Escape"
    with pytest.raises(RecipeError, match="tylko z fetcher"):
        parse_recipe({**base, "fetcher": "http"})
    with pytest.raises(RecipeError, match="container"):
        parse_recipe({**base, "detail": {"fields": {"url": "a@href"}}})
    with pytest.raises(RecipeError, match="te same nazwy"):
        parse_recipe({**base, "detail": {"container": "[role=dialog]", "fields": {"name": "h2"}}})
    assert parse_recipe(base).to_dict()["detail"] == {"container": "[role=dialog]", "fields": {"url": {"selector": "a[href^=http]", "attr": "href", "absolute": True}}}


CHROME = shutil.which("google-chrome") or shutil.which("chrome")


@pytest.mark.skipif(not CHROME or os.environ.get("SKIP_BROWSER_TESTS"), reason="needs a local Chrome")
def test_click_every_item_and_read_dialog(site, settings, monkeypatch):
    """Real stealth browser (local Chrome instead of the bundled Chromium, which tests cannot download)."""
    from cheap_scrapling import fetch

    monkeypatch.setattr(fetch, "BROWSER_DEFAULTS", {**fetch.BROWSER_DEFAULTS, "real_chrome": True})
    store = RecipeStore(settings.recipes_dir)
    store.save("katalog", parse_recipe({**DETAIL_RECIPE, "start_url": f"{site}/catalog.html", "max_items": 4,
                                        "fetch_options": {"timeout": 20000, "wait_selector": "h4"}}))
    jobs = JobManager(settings, store)
    job = jobs.wait(jobs.start("katalog")["job_id"], timeout=120)
    assert job["status"] == "done", job
    rows = list(csv.DictReader((settings.output_dir / "katalog" / "latest.csv").open(encoding="utf-8-sig")))
    assert [(r["name"], r["url"]) for r in rows] == [
        ("Adar", "https://adar.pl"), ("Ad Rem Group", "https://adrem.pl"), ("360 PAY", "https://360pay.pl"), ("Bez strony", "")]
    assert not any("nie otworzyło" in w for w in job["warnings"]), job


@pytest.mark.skipif(not CHROME or os.environ.get("SKIP_BROWSER_TESTS"), reason="needs a local Chrome")
def test_tools_inspect_click_and_test_detail(site, settings, monkeypatch):
    import json

    from cheap_scrapling import fetch
    from cheap_scrapling.server import build_server
    from tests.test_core import call

    monkeypatch.setattr(fetch, "BROWSER_DEFAULTS", {**fetch.BROWSER_DEFAULTS, "real_chrome": True})
    srv = build_server(settings)
    out = call(srv, "inspect_page", url=f"{site}/catalog.html", fetcher="browser",
               click="div:has(> div.MuiBox-root)", css_selector="[role=dialog]")
    assert "1 dopasowań" in out and 'a [href="https://adar.pl"' in out, out
    tested = json.loads(call(srv, "test_recipe", recipe={**DETAIL_RECIPE, "start_url": f"{site}/catalog.html",
                                                          "fetch_options": {"wait_selector": "h4"}}))
    assert tested["items_on_page"] == 5 and tested["details_tested_on"] == 3, tested
    assert tested["sample"][1] == {"name": "Ad Rem Group", "url": "https://adrem.pl"}
