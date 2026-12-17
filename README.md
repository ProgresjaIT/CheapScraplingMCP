# CheapScraplingMCP

Serwer MCP do taniego (w tokenach) scrapowania na silniku [Scrapling](https://github.com/D4Vinci/Scrapling).

AI ogląda stronę **raz** w skróconej formie, układa **przepis** (selektory CSS) i go testuje. Potem przepis
uruchamia się **bez AI**: Scrapling przechodzi przez strony, wyniki trafiają do CSV, a do modelu wraca tylko
podsumowanie (liczba wierszy, ścieżka pliku, ostrzeżenia). Gdy wracasz do znanej strony, AI w ogóle jej nie ogląda.

## Narzędzia

| Narzędzie | Co robi |
|---|---|
| `find_recipe(url)` | szuka zapisanego przepisu dla strony (ta sama domena, najlepiej pasująca ścieżka) |
| `inspect_page(url, fetcher, css_selector?, click?)` | skrócony szkielet strony: powtarzające się bloki z selektorami pól, linki „następna strona” i **gotowy szkic przepisu** do `test_recipe`; z `click` najpierw klika element (np. kafelek) i pokazuje okienko, które się otworzyło; limit 4000 znaków |
| `test_recipe(recipe, url?)` | uruchamia przepis na jednej stronie: 3 przykładowe wiersze, % pustych pól, następna strona; gdy coś nie gra, `problems` mówi, który selektor nie pasuje albo daje pustą wartość, i dokłada zarys pierwszego elementu, żeby poprawić przepis bez ponownego `inspect_page` |
| `save_recipe(name, recipe)` | zapisuje przepis |
| `run_recipe(name, max_pages?, start_urls?, max_items?, only_new?)` | startuje zbieranie w tle, zwraca `job_id`; `only_new=true` zapisuje tylko rekordy, których nie było we wcześniejszych CSV |
| `job_status(job_id, wait_s?)` | czeka do `wait_s` s (domyślnie 25, max 55) na koniec zadania, potem zwraca postęp, liczbę wierszy, plik CSV, ostrzeżenia i 3 przykładowe wiersze |
| `preview_results(name, offset?, rows?, run?)` | wiersze z CSV (np. firmy 6–10: `offset=5, rows=5`), bo agent nie widzi plików na serwerze |
| `list_recipes()` | wszystkie przepisy z ostatnim uruchomieniem |

Definicje narzędzi to ok. 1,5 tys. tokenów (pełny Scrapling MCP: ok. 3 tys.).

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
- `max_items`: zatrzymaj po tylu wierszach (np. 5 na test).
- `fetch_options`: opcje Scraplinga, np. dla `browser`: `{"solve_cloudflare": true, "wait_selector": ".item",
  "disable_resources": true}`, dla `http`: `{"impersonate": "firefox", "proxy": "http://…"}`.

## Dane widoczne dopiero po kliknięciu (`detail`)

Na niektórych stronach (np. katalogi w React) kafelki nie są linkami, a szczegóły, jak adres www firmy,
pokazują się w okienku po kliknięciu. Wtedy przepis z `fetcher: "browser"` dostaje sekcję `detail`:
przeglądarka Scraplinga klika po kolei każdy element, czyta pola z okienka i zamyka je.

```json
{
  "start_url": "https://catalogue.translogistica.pl/pl",
  "fetcher": "browser",
  "fetch_options": {"wait_selector": "h4"},
  "item_selector": "div:has(> div.MuiBox-root)",
  "fields": {"name": "h4"},
  "detail": {
    "container": "[role=dialog]",
    "fields": {"url": "a[href^=http]@href"},
    "close": "Escape"
  },
  "max_items": 5
}
```

`click` (opcjonalnie) to selektor wewnątrz elementu, w który kliknąć (domyślnie cały element), `close` to
`"Escape"` albo selektor przycisku zamykania, `wait_ms` i `timeout_ms` to czasy oczekiwania. Klikanie zajmuje
ok. 1 s na element, więc duże katalogi zbierają się kilka minut w tle. `test_recipe` klika tylko 3 pierwsze.
Selektory jak `div:has(> div.MuiBox-root)` muszą działać i w przeglądarce, i w parserze: zwykły CSS z `:has()`,
bez rozszerzeń Playwrighta (`:text()`, `>>`).

## Lista doładowywana przy przewijaniu lub przyciskiem (`load_more`)

Tylko `fetcher: "browser"`. Przed zbieraniem przeglądarka przewija stronę do końca albo klika „Pokaż więcej”,
aż przestaną dochodzić nowe elementy, skończy się `max_rounds` albo będzie ich co najmniej `max_items`.

```json
"load_more": {"mode": "scroll"}
"load_more": {"mode": "button", "button": "button.load-more", "max_rounds": 30, "wait_ms": 1000}
```

Listy „wirtualne”, które usuwają z kodu strony elementy przewinięte poza ekran, nie są obsługiwane.

## Szczegóły pod osobnym adresem (`detail_page`)

Gdy element listy prowadzi linkiem do własnej podstrony (np. `/produkt/123`), przepis wchodzi na każdą
z nich w tej samej sesji (z przerwą `delay_s`) i czyta dodatkowe pola. Działa z `http` i `browser`.

```json
"fields": {"name": "h3 a", "url": "h3 a@href"},
"detail_page": {"url_field": "url", "fields": {"opis": ".description", "telefon": "a[href^=tel]@href"}}
```

`url_field` to nazwa pola z linkiem. Selektory w `detail_page.fields` dotyczą całej podstrony. Nie łączy się
z `detail` (okienko po kliknięciu).

## Tylko nowe rekordy (`only_new`)

`"only_new": true` w przepisie albo `run_recipe(..., only_new=true)` zapisuje tylko rekordy, których
`dedupe_key` nie ma w żadnym wcześniejszym CSV tego przepisu w `output/<nazwa>/`. Wymaga `dedupe_key`.
Nie powstają żadne dodatkowe pliki: pamięcią są Twoje CSV, więc usunięcie starych CSV oznacza, że te rekordy
znów będą „nowe”. Przy `detail` znane elementy nie są nawet klikane (gdy `dedupe_key` jest polem z listy),
a przy `detail_page` ich podstrony nie są pobierane. `latest.csv` zawiera wtedy tylko nowe rekordy z ostatniego
uruchomienia (może być pusty).

## Generowane klasy CSS

Strony w React/Vue często mają klasy typu `sc-fbIUUY`, `eRZbPQ`, `css-z7mtfw`, które zmieniają się po każdej
aktualizacji strony. `inspect_page` je pomija i proponuje selektory odporne na takie zmiany: tagi, role
(`[role=dialog]`), atrybuty (`a[href^=http]`), stabilne klasy bibliotek (`MuiBox-root`) i `:has()`.
Gdy nic innego nie pasuje, pokazuje klasę generowaną z dopiskiem, że może się zmienić. Jeśli strona jednak
się zmieni, uruchomienie zgłosi 0 elementów albo puste pola, a agent poprawi przepis po jednym `inspect_page`.

## Pliki

W kontenerze `/shared/scraping`, na serwerze `/home/ubuntu/shared/scraping`:

```
recipes/<nazwa>.json              przepis + ostatnie uruchomienie
output/<nazwa>/<data>.csv         wynik każdego uruchomienia (UTF-8 z BOM, otwiera się w Excelu)
output/<nazwa>/latest.csv         kopia ostatniego wyniku
jobs/<job_id>.json                stan zadań
```

`jobs/` sprząta się sam (przy starcie serwera i po każdym zadaniu): znikają pliki zakończonych zadań
starsze niż 7 dni. `recipes/` i `output/` nie są nigdy ruszane automatycznie.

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
Żadnych zmiennych ani sekretów nie trzeba ustawiać (patrz niżej, wszystkie są opcjonalne).

## Instrukcja do profilu agenta

```
Scrapowanie: używaj narzędzi cheap-scrapling.
1. Zawsze najpierw find_recipe(url). Jeśli jest przepis: run_recipe, potem job_status (sam czeka na koniec, nie używaj sleep).
2. Jeśli nie ma: inspect_page(url) → ułóż przepis → test_recipe, aż przykładowe wiersze będą poprawne → save_recipe → run_recipe.
3. Nie przepisuj użytkownikowi treści stron. Podaj liczbę wierszy, ścieżkę CSV i ostrzeżenia.
4. Ostrzeżenie o pustych polach albo 0 elementów oznacza, że strona się zmieniła: inspect_page i popraw przepis (save_recipe z overwrite=true).
5. fetcher "browser" tylko gdy "http" nie wystarcza (JavaScript, blokada 403/429/503).
6. Gdy dane (np. www firmy) pokazują się dopiero po kliknięciu elementu: inspect_page z click i css_selector="[role=dialog]", potem przepis z sekcją detail.
7. Unikaj generowanych klas (sc-…, css-…, eRZbPQ): używaj tagów, ról, atrybutów i :has().
8. Pliki CSV nie są dla ciebie widoczne (bez terminala): wiersze pokazuj przez preview_results.
9. Nowy przepis zaczynaj od szkicu z inspect_page. Gdy test_recipe zwraca problems, popraw wskazane pola na podstawie item_outline, bez ponownego inspect_page.
10. Lista doładowuje się przy przewijaniu lub przyciskiem: load_more. Szczegóły pod osobnym adresem: detail_page. Użytkownik chce tylko nowości: run_recipe z only_new=true.
```

## Rozwój lokalny

```bash
python -m venv venv && venv/Scripts/pip install -r requirements-dev.txt   # Windows: venv\Scripts\...
python -m pytest            # testy na lokalnym serwerze HTTP, bez internetu; testy klikania potrzebują
                            # lokalnego Chrome (inaczej są pomijane)
python app.py               # serwer MCP na stdio
python app.py --http        # albo streamable HTTP
```

Tryb `browser` lokalnie wymaga `scrapling install` (pobiera Chromium).

## Ustawienia (wszystkie opcjonalne)

Zmienne środowiskowe, np. w dashboardzie loadera albo lokalnie w `.env`:

| Zmienna | Domyślnie | Co robi |
|---|---|---|
| `SCRAPING_DIR` | `/shared/scraping` | folder na przepisy i CSV; lokalnie np. `./var/scraping` |
| `SCRAPING_HOST_DIR` | `/home/ubuntu/shared/scraping` (w obrazie Dockera; lokalnie puste) | ta sama ścieżka widziana z hosta, pokazywana w wynikach |
| `MAX_PAGES_LIMIT` | 500 | najwięcej stron na jedno uruchomienie |
| `MIN_DELAY_S` | 0.5 | najkrótsza przerwa między stronami (s) |
| `MAX_PARALLEL_JOBS` | 2 | ile przepisów może działać naraz |
| `JOBS_KEEP_DAYS` | 7 | po ilu dniach znikają pliki zakończonych zadań z `jobs/` |

## Limity bezpieczeństwa

`MAX_PAGES_LIMIT` (domyślnie 500 stron na uruchomienie), `MIN_DELAY_S` (co najmniej 0,5 s między stronami),
`MAX_PARALLEL_JOBS` (2), jeden działający job na przepis. Odpowiedzialność za zgodność z regulaminem strony
i przepisami o danych osobowych leży po stronie użytkownika.
