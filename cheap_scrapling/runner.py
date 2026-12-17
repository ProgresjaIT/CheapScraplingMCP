"""Runs recipes in the background (no AI) and writes CSV files."""

from __future__ import annotations

import csv
import json
import os
import shutil
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from cheap_scrapling.cleanup import cleanup
from cheap_scrapling.config import Settings
from cheap_scrapling.extract import next_page_url
from cheap_scrapling.fetch import blocked_hint, open_fetcher, status_of
from cheap_scrapling.recipes import Recipe, RecipeError, RecipeStore
from cheap_scrapling.scrape import NO_LIMIT, scrape_page

EMPTY_WARN = 0.5  # warn when a field is empty in more than half the rows


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class JobManager:
    def __init__(self, settings: Settings, store: RecipeStore):
        self.s = settings
        self.store = store
        self.pool = ThreadPoolExecutor(max_workers=max(1, settings.max_parallel_jobs), thread_name_prefix="recipe")
        self.lock = threading.Lock()
        self.jobs: dict[str, dict] = {}
        self.running: set[str] = set()  # recipe names with a queued or running job
        self.busy: set[Path] = set()  # job files of unfinished jobs: cleanup must not touch them
        self._mark_interrupted()
        self.tidy()

    def tidy(self) -> dict[str, int]:
        with self.lock:
            busy = set(self.busy)
        try:
            return cleanup(self.s, busy)
        except OSError:
            return {}

    def _mark_interrupted(self) -> None:
        """Jobs left queued/running by a previous process (restart, crash) will never finish: say so."""
        if not self.s.jobs_dir.is_dir():
            return
        for p in self.s.jobs_dir.glob("*.json"):
            try:
                job = json.loads(p.read_text(encoding="utf-8"))
                if job.get("status") in ("queued", "running"):
                    job.update(status="failed", error="Przerwane restartem serwera. Uruchom run_recipe ponownie.")
                    self._persist(job)
            except (OSError, ValueError):
                continue

    # --- public API -----------------------------------------------------------------------------

    def start(self, name: str, max_pages: int | None = None, start_urls: list[str] | None = None,
              max_items: int | None = None, only_new: bool | None = None) -> dict:
        recipe = self.store.get(name)
        if start_urls:
            recipe = _with(recipe, start_urls=start_urls)
        if max_items:
            recipe = _with(recipe, max_items=max(1, int(max_items)))
        if only_new is not None:
            if only_new and not recipe.dedupe_key:
                raise RecipeError(f"only_new wymaga dedupe_key w przepisie „{name}” (np. \"url\"). Dodaj je przez save_recipe z overwrite=true.")
            recipe = _with(recipe, only_new=bool(only_new))
        pages = min(max_pages or recipe.max_pages, self.s.max_pages_limit)
        with self.lock:
            if name in self.running:
                raise RecipeError(f"Przepis „{name}” już się wykonuje. Sprawdź job_status.")
            self.running.add(name)
            job_id = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
            job = {"job_id": job_id, "recipe": name, "status": "queued", "created": _now(), "pages": 0, "items": 0,
                   "max_pages": pages, "warnings": []}
            self.jobs[job_id] = job
        self._persist(job)
        self.pool.submit(self._run, job, recipe, pages)
        return dict(job)

    def status(self, job_id: str) -> dict:
        with self.lock:
            job = self.jobs.get(job_id)
            if job:
                return dict(job)
        p = self._job_path(job_id)
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
        raise RecipeError(f"Nie ma zadania {job_id}.")

    def known_keys(self, name: str, key: str | None) -> set[str]:
        """Values of the dedupe column in every earlier CSV of this recipe (output/<name>/*.csv)."""
        found: set[str] = set()
        folder = self.s.output_dir / name
        if not key or not folder.is_dir():
            return found
        for f in folder.glob("*.csv"):
            try:
                with open(f, newline="", encoding="utf-8-sig") as fh:
                    found.update(v for r in csv.DictReader(fh) if (v := r.get(key)))
            except (OSError, csv.Error, UnicodeDecodeError):
                continue
        return found

    def sample(self, job: dict, rows: int = 3) -> list[dict]:
        """First rows of a finished job's CSV."""
        path = job.get("csv_path")
        if not path or job.get("status") != "done" or not Path(path).is_file():
            return []
        out = []
        with open(path, newline="", encoding="utf-8-sig") as fh:
            for i, r in enumerate(csv.DictReader(fh)):
                if i >= rows:
                    break
                r.pop("_source_url", None)
                out.append(r)
        return out

    def wait(self, job_id: str, timeout: float = 60) -> dict:
        """For tests and scripts: block until the job leaves queued/running."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            st = self.status(job_id)
            if st["status"] not in ("queued", "running"):
                return st
            time.sleep(0.05)
        return self.status(job_id)

    # --- worker ---------------------------------------------------------------------------------

    def _run(self, job: dict, recipe: Recipe, max_pages: int) -> None:
        name = job["recipe"]
        stamp = job["job_id"][:15]
        out_dir = self.s.output_dir / name
        out_file = out_dir / f"{stamp}.csv"
        n = 2
        while out_file.exists():  # two runs started within the same second: never overwrite an earlier result
            out_file, n = out_dir / f"{stamp}-{n}.csv", n + 1
        columns = recipe.columns + ["_source_url"]
        empties = dict.fromkeys(recipe.columns, 0)
        detail_failed, detail_errors = 0, []
        known = self.known_keys(name, recipe.dedupe_key) if recipe.only_new else set()
        seen: set[str] = set(known)
        duplicates = known_skipped = 0
        delay = max(recipe.delay_s, self.s.min_delay_s)
        with self.lock:
            self.busy.add(self._job_path(job["job_id"]))
        self._update(job, status="running", started=_now(), file=self.s.display_path(out_file), csv_path=str(out_file))
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            with open(out_file, "w", newline="", encoding="utf-8-sig") as fh, open_fetcher(recipe.fetcher, recipe.fetch_options) as get:
                writer = csv.DictWriter(fh, fieldnames=columns)
                writer.writeheader()
                pages = 0
                for start in recipe.start_urls:
                    url, visited = start, set()
                    while url and pages < max_pages and url not in visited and self._left(job, recipe) > 0:
                        visited.add(url)
                        if pages:
                            time.sleep(delay)
                        res = scrape_page(get, url, recipe, self._left(job, recipe), known or None, delay)
                        page, rows = res.page, res.rows
                        detail_failed += res.detail_failed
                        detail_errors += res.detail_errors
                        known_skipped += res.known_skipped
                        pages += 1
                        status = status_of(page)
                        if res.total_items and not rows:  # every item already known: look further
                            self._update(job, pages=pages)
                            url = next_page_url(page, recipe.next_page_selector)
                            continue
                        if not rows:
                            msg = f"Strona {url}: 0 elementów dla item_selector (status {status}).{blocked_hint(status, recipe.fetcher)}"
                            if job["items"] == 0 and url == start and start == recipe.start_urls[0]:
                                raise RecipeError(msg + " Przepis prawdopodobnie nieaktualny: zrób inspect_page i popraw selektory.")
                            self._warn(job, msg)
                            break
                        for r in rows:
                            if recipe.dedupe_key:
                                key = r.get(recipe.dedupe_key, "")
                                if key and key in known:
                                    known_skipped += 1
                                    continue
                                if key and key in seen:
                                    duplicates += 1
                                    continue
                                seen.add(key)
                            for k in empties:
                                empties[k] += not r.get(k)
                            writer.writerow({**r, "_source_url": url})
                            job["items"] += 1
                        fh.flush()
                        self._update(job, pages=pages)
                        url = next_page_url(page, recipe.next_page_selector)
                if pages >= max_pages and url and self._left(job, recipe) > 0:
                    self._warn(job, f"Zatrzymano na limicie max_pages={max_pages}; są kolejne strony.")
            if detail_failed:
                what = "Okienko szczegółów nie otworzyło się" if recipe.detail else "Nie udało się odczytać podstrony"
                self._warn(job, f"{what} dla {detail_failed} elementów (puste pola szczegółów). "
                                f"Przykład: {detail_errors[0] if detail_errors else '-'}")
            items = job["items"]
            if items:
                for k, n in empties.items():
                    if n / items > EMPTY_WARN:
                        self._warn(job, f"Pole „{k}” puste w {round(100 * n / items)}% wierszy: selektor może być zły lub nieaktualny.")
            shutil.copyfile(out_file, out_dir / "latest.csv")
            extra = {"known_skipped": known_skipped} if recipe.only_new else {}
            self._update(job, status="done", finished=_now(), duplicates_skipped=duplicates,
                         latest=self.s.display_path(out_dir / "latest.csv"), **extra)
        except Exception as e:  # noqa: BLE001 - the job reports every failure instead of dying silently
            detail = str(e) if isinstance(e, RecipeError) else f"{type(e).__name__}: {e}"
            self._update(job, status="failed", finished=_now(), error=detail[:1000])
            if not isinstance(e, RecipeError):
                traceback.print_exc()
        finally:
            with self.lock:
                self.running.discard(name)
                self.busy.discard(self._job_path(job["job_id"]))
            try:
                self.store.set_last_run(name, {k: job.get(k) for k in ("job_id", "status", "finished", "items", "pages", "file", "warnings", "error")})
            except Exception:  # noqa: BLE001 - a missing recipe file must not hide the job result
                pass
            self.tidy()

    # --- helpers --------------------------------------------------------------------------------

    @staticmethod
    def _left(job: dict, recipe: Recipe) -> int:
        return (recipe.max_items - job["items"]) if recipe.max_items else NO_LIMIT

    def _warn(self, job: dict, msg: str) -> None:
        if len(job["warnings"]) < 10:
            job["warnings"].append(msg)

    def _update(self, job: dict, **kw) -> None:
        with self.lock:
            job.update(kw)
        self._persist(job)

    def _job_path(self, job_id: str) -> Path:
        if not all(c.isalnum() or c == "-" for c in job_id):
            raise RecipeError("Nieprawidłowe job_id.")
        return self.s.jobs_dir / f"{job_id}.json"

    def _persist(self, job: dict) -> None:
        try:
            self.s.jobs_dir.mkdir(parents=True, exist_ok=True)
            p = self._job_path(job["job_id"])
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, p)
        except OSError:
            pass


def _with(recipe: Recipe, **changes) -> Recipe:
    from dataclasses import replace

    return replace(recipe, **changes)
