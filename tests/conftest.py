import os
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

# The local test server must not go through any proxy configured in the environment.
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"

NAV = "".join(f'<li class="menu-item"><a href="/c{i}.html">Kategoria {i}</a></li>' for i in range(8))


def product(i: int) -> str:
    return (f'<article class="product card"><h3><a href="/p/{i}.html" title="Książka numer {i}">Książka {i}</a></h3>'
            f'<p class="price">{10 + i},99 zł</p><p class="stock">Dostępna</p></article>')


def page(n: int, ids: list[int], last: bool) -> str:
    nxt = "" if last else f'<li class="next"><a href="page-{n + 1}.html">następna</a></li>'
    return (f'<html><head><title>Sklep, strona {n}</title><script>var x=1;</script></head><body>'
            f'<header><nav><ul>{NAV}</ul></nav></header>'
            f'<main><section><ol class="row">{"".join(product(i) for i in ids)}</ol></section>'
            f'<ul class="pager"><li class="current">Strona {n}</li>{nxt}</ul></main>'
            f'<footer><ul>{"".join(f"<li><a href=/f{i}>Stopka {i}</a></li>" for i in range(4))}</ul></footer></body></html>')


@pytest.fixture(scope="session")
def site(tmp_path_factory):
    root: Path = tmp_path_factory.mktemp("site")
    shop = root / "shop"
    shop.mkdir()
    (shop / "page-1.html").write_text(page(1, list(range(1, 6)), False), encoding="utf-8")
    (shop / "page-2.html").write_text(page(2, list(range(6, 11)), False), encoding="utf-8")
    (shop / "page-3.html").write_text(page(3, [10, 11, 12], True), encoding="utf-8")  # 10 repeats: dedupe
    (shop / "empty.html").write_text("<html><body><p>Nic tu nie ma</p></body></html>", encoding="utf-8")
    (shop / "catalog.html").write_text(CATALOG_JS, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(root))
    handler.log_message = lambda *a, **k: None
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/shop"
    httpd.shutdown()


@pytest.fixture
def settings(tmp_path):
    from cheap_scrapling.config import Settings

    return Settings(scraping_dir=tmp_path / "scraping", host_dir="/home/ubuntu/shared/scraping", min_delay_s=0.0)


RECIPE = {
    "item_selector": "article.product",
    "fields": {"title": "h3 a@title", "url": "h3 a@href", "price": {"selector": ".price", "regex": r"([\d,]+)"}},
    "next_page_selector": "li.next a",
    "dedupe_key": "url",
    "delay_s": 0,
}


# A JavaScript catalogue like catalogue.translogistica.pl: generated class names, tiles without links,
# the company website shown only in a dialog after a click.
EXHIBITORS = [("Adar", "https://adar.pl"), ("Ad Rem Group", "https://adrem.pl"), ("360 PAY", "https://360pay.pl"),
              ("Bez strony", ""), ("Alegre", "https://alegre.pl")]
TILE = ('<div class="sc-fbIUUY eRZbPQ"><div class="MuiBox-root css-0"><img alt="{n}">'
        '<h4 class="sc-dvXWSs iPIfgO">{n}</h4><p class="css-z7mtfw">Stoisko: P1</p></div></div>')
CATALOG_STATIC = ('<html><head><title>Katalog</title></head><body><div id="root"><div class="sc-jffFOs iTgpgq">'
                  + "".join(TILE.format(n=n) for n, _ in EXHIBITORS) + "</div></div></body></html>")
CATALOG_JS = """<html><head><title>Katalog</title></head><body><div id="root"></div><script>
const data = %s;
const grid = document.createElement('div'); grid.className = 'sc-jffFOs iTgpgq';
for (const [n, w] of data) {
  const t = document.createElement('div'); t.className = 'sc-fbIUUY eRZbPQ';
  t.innerHTML = '<div class="MuiBox-root css-0"><img alt="' + n + '"><h4 class="sc-dvXWSs iPIfgO">' + n + '</h4><p class="css-z7mtfw">Stoisko: P1</p></div>';
  t.onclick = () => setTimeout(() => {
    const m = document.createElement('div'); m.className = 'MuiDialog-root MuiModal-root css-1egf66k';
    m.innerHTML = '<div role="dialog"><h2>' + n + '</h2>' + (w ? '<a href="' + w + '" target="_blank">' + w + '</a>' : '') + '</div>';
    document.body.appendChild(m);
    const h = e => { if (e.key === 'Escape') { m.remove(); document.removeEventListener('keydown', h); } };
    document.addEventListener('keydown', h);
  }, 150);
  grid.appendChild(t);
}
setTimeout(() => document.getElementById('root').appendChild(grid), 300);
</script></body></html>""" % __import__("json").dumps(EXHIBITORS)
