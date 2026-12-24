"""Run ingesters: python -m threatlens.ingest.run [--force | --check] [--only attack kev ...]"""

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from threatlens.config import settings
from threatlens.ingest import attack, certfr, diff, kev, pins, processed_path, sigma

INGESTERS = {"attack": attack, "kev": kev, "sigma": sigma, "certfr": certfr}


@dataclass
class IngestResult:
    """Keep the current run's changes distinct from earlier reports on disk."""

    manifest: dict
    changes: dict[str, diff.SourceDiff]
    failed: set[str]
    confirmed: set[str]


def guard_live_paths() -> None:
    """Keep live downloads and processed files out of the benchmark directories."""
    if settings.index_path is not None:
        raise SystemExit("Unset INDEX_PATH before live ingestion")
    data = Path(__file__).resolve().parents[3] / "data"
    root = settings.data_dir.resolve()
    for path in (settings.index_dir, settings.raw_dir, settings.processed_dir, root / "changes"):
        resolved = path.resolve()
        if not resolved.is_relative_to(root):
            raise SystemExit(f"Live path must stay under DATA_DIR: {path}")
        if any(resolved.is_relative_to((data / d).resolve()) for d in ("index", "processed")):
            raise SystemExit("Use DATA_DIR=data/live to keep the pinned corpus untouched")


def _probe(name: str, stored: dict) -> tuple[str | None, str | None]:
    """An unavailable version must never make a stale cache look current."""
    try:
        validator = kev.head_validator() if name == "kev" else None
        if validator and validator == stored.get("validator") and stored.get("ref"):
            return stored["ref"], validator
        return INGESTERS[name].remote_version(), validator
    except Exception as e:
        print(f"[!!] {name:7s} version unavailable: {e}", file=sys.stderr)
        return None, None


def _check(names: list[str], manifest: dict) -> None:
    """Count only confirmed changes, even though a failed probe would force ingestion."""
    rows = []
    for name in dict.fromkeys(names):
        stored = manifest.get(name, {})
        ref = stored.get("ref", "missing")
        version, _ = _probe(name, stored)
        if not version:
            status = "unknown"
        elif version == ref:
            status = "unchanged"
        else:
            status = "changed"
        rows.append((f"{name:7s} stored={ref}  remote={version or 'unknown'}", status))

    width = max((len(row) for row, _ in rows), default=0)
    for row, status in rows:
        print(f"{row:<{width}}  {status}")
    changed = sum(status == "changed" for _, status in rows)
    noun = "source" if len(rows) == 1 else "sources"
    print(f"{changed} of {len(rows)} {noun} changed")


def _ingest(
    name: str, stored: dict, *, force: bool
) -> tuple[dict | None, diff.SourceDiff | None, bool]:
    """Keep the pinned cache policy and force fresh downloads for live changes."""
    validator = None
    path = processed_path(name)
    before = None
    if pins.pinned():
        version = pins.ref(name)
    else:
        version, validator = _probe(name, stored)
        if not force and version and version == stored.get("ref") and path.is_file():
            if validator and validator != stored.get("validator"):
                return {**stored, "validator": validator}, None, True
            return None, None, True
        before = diff.document_hashes(path) if path.exists() else {}
        force = True

    n = INGESTERS[name].ingest(force=force)
    # A fallback download can succeed even though the upstream check failed.
    confirmed = bool(version)
    if name == "kev" and not pins.pinned():
        # A mirror fallback or a change between requests can yield a different catalog.
        actual = kev.downloaded_version()
        if actual != version:
            validator = None
            confirmed = False
        version = actual
    entry = {
        "ref": version or "unknown",
        "documents": n,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest()[:16],
        "ingested_at": datetime.now(UTC).strftime("%Y-%m-%d"),
    }
    if validator:
        entry["validator"] = validator
    delta = diff.compare(before, diff.document_hashes(path)) if before is not None else None
    return entry, delta, confirmed


def read_manifest() -> dict:
    path = settings.processed_dir / "manifest.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def refresh(names: list[str], *, force: bool = False, verbose: bool = False) -> IngestResult:
    """Share one probe and ingestion pass between the two commands."""
    if not pins.pinned():
        guard_live_paths()
    manifest = read_manifest()
    dirty = False
    changes = {}
    failed = set()
    confirmed = set()
    for name in dict.fromkeys(names):
        try:
            entry, delta, verified = _ingest(name, manifest.get(name, {}), force=force)
        except Exception as e:  # keep going if one source is down
            failed.add(name)
            print(f"[!!] {name:7s} failed: {e}", file=sys.stderr)
            continue
        if verified:
            confirmed.add(name)
        if entry is not None:
            manifest[name] = entry
            dirty = True
        if delta is not None:
            changes[name] = delta
        if verbose:
            status = "ok" if pins.pinned() or delta is not None else "skip"
            m = manifest[name]
            print(f"[{status}] {name:7s} {m['documents']:6d} documents  ({m['ref']})")
    if changes:
        print(f"Document changes: {diff.write_report(changes)}")
    if dirty:
        path = settings.processed_dir / "manifest.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        tmp.replace(path)
    return IngestResult(manifest, changes, failed, confirmed)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser()
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--force", action="store_true", help="re-download raw files")
    mode.add_argument(
        "--check", action="store_true", help="compare versions without ingesting or writing"
    )
    p.add_argument("--only", nargs="*", choices=list(INGESTERS), default=list(INGESTERS))
    args = p.parse_args(argv)
    if args.check:
        _check(args.only, read_manifest())
    else:
        refresh(args.only, force=args.force, verbose=True)


if __name__ == "__main__":
    main()
