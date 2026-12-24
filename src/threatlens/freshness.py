"""Use the selected index's corpus for both the freshness display and the answer prompt."""

import json
from datetime import UTC, date, datetime
from pathlib import Path

from threatlens.config import settings
from threatlens.ingest import pins

LABELS = {"kev": "KEV", "attack": "ATT&CK", "sigma": "Sigma", "certfr": "CERT-FR"}


def _read(path: Path) -> dict:
    """Missing or unreadable metadata should not prevent answering a question."""
    try:
        value = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _day(value: str | None) -> date | None:
    """Use UTC calendar dates, including for old manifests with date-only fields."""
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(UTC).date() if stamp.tzinfo else stamp.date()
    except ValueError:
        return None


def _checked(entry: dict) -> str | None:
    """Older updaters stamped even failed attempts as successful checks."""
    if "last_attempt_at" not in entry and (
        entry.get("status") == "failed" or entry.get("ref") == "unknown"
    ):
        return None
    value = entry.get("last_checked_at")
    return value if _day(value) else None


def _change_dates(root: Path, missing: set[str]) -> dict[str, str]:
    """Find the newest nonempty diff per legacy source, including same-second runs."""
    dates = {}
    for path in sorted((root / "changes").glob("*.json"), reverse=True):
        try:
            stamp = datetime.strptime(path.stem.split("_")[0], "%Y-%m-%dT%H%M%S")
        except ValueError:
            continue
        for name, delta in _read(path).items():
            if name in missing and isinstance(delta, dict) and any(delta.values()):
                dates.setdefault(name, stamp.replace(tzinfo=UTC).isoformat())
        if len(dates) == len(missing):
            break
    return dates


def live_sources(root: Path, state: dict) -> dict[str, dict]:
    """Read old manifests without a migration or any writes from the API."""
    entries = state.get("sources", {})
    if not isinstance(entries, dict):
        return {}
    sources = {}
    for name, entry in entries.items():
        if isinstance(entry, dict):
            sources[name] = {
                **entry,
                "last_attempt_at": entry.get("last_attempt_at", entry.get("last_checked_at")),
                "last_checked_at": _checked(entry),
            }
    missing = {name for name, entry in sources.items() if "last_changed_at" not in entry}
    if missing:
        for name, stamp in _change_dates(root, missing).items():
            sources[name]["last_changed_at"] = stamp
    return sources


def _pinned_versions() -> dict[str, str]:
    """An explicit benchmark index takes precedence over the ingestion mode."""
    return {
        "kev": pins.KEV_COMMIT[:12],
        "attack": pins.ATTACK_TAG,
        "sigma": pins.SIGMA_TAG,
        "certfr": pins.ref("certfr"),
    }


def source_report() -> dict:
    """Read the active corpus without opening the vector store or contacting upstream."""
    index = settings.index_dir.resolve()
    root = index.parent
    live = index.match("live/index")
    if live:
        state = _read(root / "manifest.json")
        entries = live_sources(root, state)
    else:
        entries = _read(root / "processed" / "manifest.json")

    versions = {} if live else _pinned_versions()
    today = datetime.now(UTC).date()
    rows = []
    for name in LABELS:
        entry = entries.get(name, {})
        if not isinstance(entry, dict):
            entry = {}
        checked = entry.get("last_checked_at") if live else None
        day = _day(checked)
        age = (today - day).days if day else None
        rows.append(
            {
                "source": name,
                "version": entry.get("ref", versions.get(name)),
                "documents": entry.get("documents"),
                "ingested_at": entry.get("ingested_at"),
                "last_attempt_at": entry.get("last_attempt_at"),
                "last_checked_at": checked,
                "last_changed_at": entry.get("last_changed_at"),
                "age_days": age,
                "stale": age is not None and age > 7,
                "status": entry.get("status", "unknown") if live else "pinned",
            }
        )
    return {"mode": "live" if live else "pinned", "sources": rows}


def corpus_line() -> str:
    """Keep the benchmark prompt identical and put only verified dates in live answers."""
    index = settings.index_dir.resolve()
    if not index.match("live/index"):
        return ""
    state = _read(index.parent / "manifest.json")
    entries = state.get("sources")
    if state.get("index_pending") or not isinstance(entries, dict):
        return ""
    dates = []
    for name, label in LABELS.items():
        entry = entries.get(name)
        if isinstance(entry, dict) and (day := _day(_checked(entry))):
            dates.append(f"{label} {day}")
    return "Corpus as of: " + ", ".join(dates) + "." if dates else ""
