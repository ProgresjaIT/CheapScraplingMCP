# CheapScraplingMCP

Serwer MCP do tanich (w tokenach) scrapowania na silniku [Scrapling](https://github.com/D4Vinci/Scrapling).

AI ogląda stronę **raz** w skróconej formie, układa **przepis** (selektory CSS) i go testuje. Potem przepis
uruchamia się **bez AI**: Scrapling przechodzi przez strony, wyniki trafiają do CSV, a do modelu wraca tylko
podsumowanie (liczba wierszy, ścieżka pliku, ostrzeżenia). Gdy wracasz do znanej strony, AI w ogóle jej nie ogląda.

## Narzędzia

| Narzędzie | Co robi |
|---|---|
| `find_recipe(url)` | szuka zapisanego przepisu dla strony (ta sama domena, najlepiej pasująca ścieżka) |
| `inspect_page(url, fetcher, css_selector?)` | skrócony szkielet strony: powtarzające się bloki z selektorami pól, linki „następna strona”; limit 4000 znaków |
| `test_recipe(recipe, url?)` | uruchamia przepis na jednej stronie: 3 przykładowe wiersze, % pustych pól, następna strona |
| `save_recipe(name, recipe)` | zapisuje przepis |
| `run_recipe(name, max_pages?, start_urls?)` | startuje zbieranie w tle, zwraca `job_id` |
| `job_status(job_id)` | postęp, liczba wierszy, plik CSV, ostrzeżenia |
| `list_recipes()` | wszystkie przepisy z ostatnim uruchomieniem |

Definicje narzędzi to ok. 1 tys. tokenów (pełny Scrapling MCP: ok. 3 tys.).

## Przepis

```json
{
  "start_url": "https://books.toscrape.com/catalogue/page-1.html",
  "item_selector": "article.product_pod",
  "fields": {
    "title": "h3 a@title",
    "url": "h3 a@href",
    "price": ".price_color",
    "rating": {"selector": "p.star-rating", "attr": "class", "regex": "star-rating (\\w+)"}
  },
  "next_page_selector": "li.next a",
  "fetcher": "http",
  "max_pages": 50,
  "delay_s": 1.0,
  "dedupe_key": "url",
  "description": "Katalog książek, wszystkie strony"
}
```

- Pole w skrócie: `"selektor"` daje tekst, `"selektor@atrybut"` atrybut (`@href`/`@src` od razu jako pełny adres),
  `"@data-id"` atrybut samego bloku.
- `fetcher`: `http` (domyślny, szybki, podszywa się pod przeglądarkę na poziomie TLS) albo `browser` (Chromium
  w trybie stealth: strony w JavaScripcie, ochrona przed botami).
- `fetch_options`: opcje Scraplinga, np. dla `browser`: `{"solve_cloudflare": true, "wait_selector": ".item",
  "disable_resources": true}`, dla `http`: `{"impersonate": "firefox", "proxy": "http://…"}`.

## Pliki

W kontenerze `/shared/scraping`, na serwerze `/home/ubuntu/shared/scraping`:

```
recipes/<nazwa>.json              przepis + ostatnie uruchomienie
output/<nazwa>/<data>.csv         wynik każdego uruchomienia (UTF-8 z BOM, otwiera się w Excelu)
output/<nazwa>/latest.csv         kopia ostatniego wyniku
jobs/<job_id>.json                stan zadań
```

## Instalacja przez mcp_loader

1. Na serwerze przygotuj folder (kontener działa jako uid 10010):
   ```bash
   sudo mkdir -p /home/ubuntu/shared/scraping
   sudo chown -R 10010:10010 /home/ubuntu/shared/scraping
   ```
2. W czacie z profilem MCP_Installer:
   ```
   Zainstaluj serwer MCP z https://github.com/<twoje-konto>/CheapScraplingMCP
   - name: cheap-scrapling
   - template: dockerfile
   - transport: stdio
   Sekrety nie są potrzebne. Po instalacji zrób mcp_test("cheap-scrapling").
   ```
   Komendę startową (`python /app/app.py`) loader odczyta z obrazu.
3. Przy zatwierdzaniu: limit pamięci 1,5–3 GB (Chromium), profil agenta, który ma scrapować.
4. Opcjonalnie w `.env` serwera: `SCRAPING_HOST_DIR=/home/ubuntu/shared/scraping`, żeby wyniki podawały ścieżkę z hosta.

## Instrukcja do profilu agenta

```
Scrapowanie: używaj narzędzi cheap-scrapling.
1. Zawsze najpierw find_recipe(url). Jeśli jest przepis: run_recipe, potem job_status co 15–30 s.
2. Jeśli nie ma: inspect_page(url) → ułóż przepis → test_recipe, aż przykładowe wiersze będą poprawne → save_recipe → run_recipe.
3. Nie przepisuj użytkownikowi treści stron. Podaj liczbę wierszy, ścieżkę CSV i ostrzeżenia.
4. Ostrzeżenie o pustych polach albo 0 elementów oznacza, że strona się zmieniła: inspect_page i popraw przepis (save_recipe z overwrite=true).
5. fetcher "browser" tylko gdy "http" nie wystarcza (JavaScript, blokada 403/429/503).
```

## Rozwój lokalny

```bash
python -m venv venv && venv/Scripts/pip install -r requirements-dev.txt   # Windows: venv\Scripts\...
cp .env.example .env
python -m pytest            # testy na lokalnym serwerze HTTP, bez internetu
python app.py               # serwer MCP na stdio
python app.py --http        # albo streamable HTTP
```

Tryb `browser` lokalnie wymaga `scrapling install` (pobiera Chromium).

## Limity bezpieczeństwa

`MAX_PAGES_LIMIT` (domyślnie 500 stron na uruchomienie), `MIN_DELAY_S` (co najmniej 0,5 s między stronami),
`MAX_PARALLEL_JOBS` (2), jeden działający job na przepis. Odpowiedzialność za zgodność z regulaminem strony
i przepisami o danych osobowych leży po stronie użytkownika.
