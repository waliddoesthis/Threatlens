"""Refresh the isolated live corpus with python -m threatlens.update."""

import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from filelock import FileLock, Timeout

from threatlens.config import settings
from threatlens.index import build
from threatlens.ingest import run

DATA = Path(__file__).resolve().parents[2] / "data"
LOCK_TTL = 2 * 60 * 60


def _guard() -> None:
    """Validate the actual destinations before making even a lock file or a request."""
    if settings.data_pin != "latest":
        raise SystemExit("Updates require DATA_PIN=latest")
    live = DATA.resolve() / "live"
    if settings.data_dir.resolve() != live:
        raise SystemExit("Updates require DATA_DIR=data/live")
    run.guard_live_paths()
    if settings.index_dir.resolve().is_relative_to((DATA / "index").resolve()):
        raise SystemExit("Refusing to update the pinned index")


@contextmanager
def _update_lock() -> Iterator[None]:
    """Reclaim an abandoned file after two hours, never an active writer's OS lock."""
    root = settings.data_dir
    root.mkdir(parents=True, exist_ok=True)
    path = root / "update.lock"
    try:
        age = time.time() - path.stat().st_mtime
    except FileNotFoundError:
        age = None
    if age is not None and age <= LOCK_TTL:
        raise SystemExit(f"Another update is running ({path})")
    lock = FileLock(path, timeout=0)
    try:
        lock.acquire()
    except Timeout:
        raise SystemExit(f"Another update is running ({path})") from None
    try:
        if age is not None:
            print("Reclaimed stale update.lock")
        yield
    finally:
        try:
            # POSIX keeps the inode after unlock. No writer queues here (timeout=0).
            if os.name == "posix":
                path.unlink(missing_ok=True)
        finally:
            lock.release()


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _save(path: Path, state: dict) -> None:
    """Allow readers to see only a complete check result."""
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(path)


def _summarize(result: run.IngestResult, checked_at: str) -> dict:
    """Distinguish a successful check from the last time the source was ingested."""
    sources = {}
    for name in run.INGESTERS:
        entry = result.manifest.get(name, {})
        delta = result.changes.get(name, {})
        added, changed, removed = (len(delta.get(k, [])) for k in ("added", "changed", "removed"))
        status = "changed" if added or changed or removed else "unchanged"
        if name in result.failed:
            status = "failed"
        sources[name] = {**entry, "last_checked_at": checked_at, "status": status}
        print(
            f"{name:7} {entry.get('documents', 0):>6,} docs  +{added} ~{changed} -{removed}  "
            f"({entry.get('ref', 'unknown')})  {status}"
        )
    return sources


def main() -> None:
    _guard()
    with _update_lock():
        path = settings.data_dir / "manifest.json"
        previous = _read(path)
        meta = _read(settings.index_dir / "meta.json")
        result = run.refresh(list(run.INGESTERS))
        checked_at = datetime.now(UTC).isoformat()
        sources = _summarize(result, checked_at)
        # A failed build can leave ingestion ahead of the index even after versions match.
        pending = previous.get("index_pending", False) or any(
            any(delta.values()) for delta in result.changes.values()
        )
        full = meta.get("complete") is not True
        state = {
            "last_checked_at": checked_at,
            "sources": sources,
            "index_pending": full or pending,
        }
        _save(path, state)
        if full or pending:
            if not any(settings.processed_dir.glob("*.jsonl")):
                raise SystemExit("No live documents available to index")
            print("Index: full build" if full else "Index: incremental build")
            # Readers release this lock after the current search when index_pending is set.
            with FileLock(settings.data_dir / "store.lock", timeout=30):
                build.build(incremental=not full)
            state["index_pending"] = False
            _save(path, state)
        else:
            print("Index: unchanged, build skipped")
        if result.failed:
            raise SystemExit("Failed sources: " + ", ".join(sorted(result.failed)))


if __name__ == "__main__":
    main()
