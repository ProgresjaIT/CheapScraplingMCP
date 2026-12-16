"""Keeps jobs/ tidy: old status files of finished jobs go. recipes/ and output/ are never touched."""

from __future__ import annotations

import json
import time
from pathlib import Path

from cheap_scrapling.config import Settings

TMP_MAX_AGE_S = 24 * 3600


def _unlink(p: Path) -> bool:
    try:
        p.unlink()
        return True
    except OSError:
        return False


def cleanup(s: Settings, busy: set[Path] | frozenset = frozenset(), now: float | None = None) -> dict[str, int]:
    """Deletes job files of finished jobs older than jobs_keep_days and leftover jobs/*.tmp files.
    Unfinished jobs and files in `busy` are kept."""
    now = time.time() if now is None else now
    removed = {"jobs": 0, "tmp": 0}
    if not s.jobs_dir.is_dir():
        return removed
    for p in s.jobs_dir.glob("*.json"):
        if p in busy or now - p.stat().st_mtime < s.jobs_keep_days * 86400:
            continue
        try:
            status = json.loads(p.read_text(encoding="utf-8")).get("status")
        except (OSError, ValueError):
            status = None
        if status not in ("queued", "running") and _unlink(p):
            removed["jobs"] += 1
    for f in s.jobs_dir.glob("*.tmp"):
        if now - f.stat().st_mtime > TMP_MAX_AGE_S and _unlink(f):
            removed["tmp"] += 1
    return removed
