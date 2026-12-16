"""Settings from environment variables (optionally a local .env file for development)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def load_dotenv(path: Path) -> None:
    """Minimal KEY=VALUE loader; real environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.split(" #", 1)[0].strip().strip("'\""))


@dataclass(frozen=True)
class Settings:
    scraping_dir: Path
    # Optional: the same folder as seen on the host (e.g. /home/ubuntu/shared/scraping), shown in results.
    host_dir: str = ""
    max_pages_limit: int = 500
    min_delay_s: float = 0.5
    max_parallel_jobs: int = 2
    jobs_keep_days: float = 7  # finished job status files older than this are deleted

    @property
    def recipes_dir(self) -> Path:
        return self.scraping_dir / "recipes"

    @property
    def output_dir(self) -> Path:
        return self.scraping_dir / "output"

    @property
    def jobs_dir(self) -> Path:
        return self.scraping_dir / "jobs"

    def display_path(self, p: Path) -> str:
        """Path as the user sees it on the host, when SCRAPING_HOST_DIR is set."""
        if not self.host_dir:
            return str(p)
        try:
            return str(Path(self.host_dir) / p.relative_to(self.scraping_dir)).replace("\\", "/")
        except ValueError:
            return str(p)

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv(Path(os.environ.get("CHEAP_SCRAPLING_ENV_FILE", ".env")))
        e = os.environ.get
        return cls(
            scraping_dir=Path(e("SCRAPING_DIR", "/shared/scraping")),
            host_dir=e("SCRAPING_HOST_DIR", "").strip(),
            max_pages_limit=int(e("MAX_PAGES_LIMIT", "500")),
            min_delay_s=float(e("MIN_DELAY_S", "0.5")),
            max_parallel_jobs=int(e("MAX_PARALLEL_JOBS", "2")),
            jobs_keep_days=float(e("JOBS_KEEP_DAYS", "7")),
        )
