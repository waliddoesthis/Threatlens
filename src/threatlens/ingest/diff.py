"""Compare live source snapshots independently of JSONL row order and fetch history."""

import hashlib
import json
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory

from threatlens.config import settings
from threatlens.schema import Document, read_jsonl

SourceDiff = dict[str, list[str]]

# Normalize older JSONL too. Other lists may carry meaningful order.
_UNORDERED = {
    "attack": ("tactics", "platforms", "mitigations"),
    "sigma": ("techniques",),
    "certfr": ("cves",),
}


def document_hash(doc: Document) -> str:
    """Keep field boundaries and metadata-only edits, including mitigation links."""
    metadata = doc.metadata.copy()
    for key in _UNORDERED.get(doc.source, ()):
        if isinstance(metadata.get(key), list):
            metadata[key] = sorted(metadata[key])
    fields = {"title": doc.title, "text": doc.text, "url": doc.url, "metadata": metadata}
    encoded = json.dumps(fields, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def document_hashes(path: Path) -> dict[str, str]:
    """Retain just ids and digests before an ingester replaces its JSONL."""
    hashes = {}
    for doc in read_jsonl(path):
        if doc.id in hashes:
            raise ValueError(f"Duplicate document id {doc.id} in {path}")
        hashes[doc.id] = document_hash(doc)
    return hashes


def compare(before: dict[str, str], after: dict[str, str]) -> SourceDiff:
    """Sort each group so input order never affects reports."""
    return {
        "added": sorted(after.keys() - before.keys()),
        "changed": sorted(k for k in before.keys() & after.keys() if before[k] != after[k]),
        "removed": sorted(before.keys() - after.keys()),
    }


def write_report(changes: dict[str, SourceDiff]) -> Path:
    """Publish a complete file without replacing another run, even in the same second."""
    folder = settings.data_dir / "changes"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H%M%S")
    with TemporaryDirectory(dir=folder) as temp:
        staged = Path(temp) / "report.tmp"
        staged.write_text(json.dumps(changes, indent=2, sort_keys=True), encoding="utf-8")
        for i in count():
            path = folder / (f"{stamp}_{i:03}.json" if i else f"{stamp}.json")
            try:
                path.hardlink_to(staged)
            except FileExistsError:
                continue
            return path
