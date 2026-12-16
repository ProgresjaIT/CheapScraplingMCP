import json
import os
import time

from cheap_scrapling.cleanup import cleanup
from cheap_scrapling.recipes import RecipeStore, parse_recipe
from cheap_scrapling.runner import JobManager
from tests.conftest import RECIPE

DAY = 86400


def touch(path, text="x", age_days=0.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    t = time.time() - age_days * DAY
    os.utime(path, (t, t))
    return path


def test_cleanup_only_touches_finished_old_jobs(settings):
    jobs = settings.jobs_dir
    old_done = touch(jobs / "a.json", json.dumps({"status": "done"}), age_days=8)
    old_failed = touch(jobs / "b.json", json.dumps({"status": "failed"}), age_days=30)
    old_running = touch(jobs / "c.json", json.dumps({"status": "running"}), age_days=30)
    fresh_done = touch(jobs / "d.json", json.dumps({"status": "done"}), age_days=1)
    busy_old = touch(jobs / "e.json", json.dumps({"status": "done"}), age_days=30)
    stale_tmp = touch(jobs / "f.tmp", age_days=2)
    old_runs = [touch(settings.output_dir / "shop" / f"20200101-00000{i}.csv", age_days=400) for i in range(8)]
    recipe = touch(settings.recipes_dir / "shop.json", "{}", age_days=400)
    recipe_tmp = touch(settings.recipes_dir / "shop.tmp", age_days=400)

    assert cleanup(settings, {busy_old}) == {"jobs": 2, "tmp": 1}
    assert not old_done.exists() and not old_failed.exists() and not stale_tmp.exists()
    assert old_running.exists() and fresh_done.exists() and busy_old.exists()
    assert all(f.exists() for f in old_runs) and recipe.exists() and recipe_tmp.exists()


def test_runs_tidy_jobs_and_keep_every_csv(site, settings):
    store = RecipeStore(settings.recipes_dir)
    store.save("shop", parse_recipe({**RECIPE, "start_url": f"{site}/page-1.html", "max_pages": 1}))
    old_job = touch(settings.jobs_dir / "20200101-000000-aaaaaa.json", json.dumps({"status": "done"}), age_days=30)
    old_csv = [touch(settings.output_dir / "shop" / f"20200101-00000{i}.csv") for i in range(6)]
    jobs = JobManager(settings, store)
    assert not old_job.exists()  # tidied at start
    job = jobs.wait(jobs.start("shop")["job_id"])
    assert job["status"] == "done" and (settings.jobs_dir / f"{job['job_id']}.json").exists()
    assert all(f.exists() for f in old_csv)
    assert len(list((settings.output_dir / "shop").iterdir())) == 6 + 2  # old runs + this run + latest.csv
    assert jobs.sample(job)[0]["title"] == "Książka numer 1"
