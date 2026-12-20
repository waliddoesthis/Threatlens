"""SigmaHQ detection rules (YAML) from a GitHub archive (pinned release tag, or master).

Falls back to a shallow `git clone` when the archive download is refused (some proxies
allow git but not codeload.github.com).
"""

import shutil
import subprocess
import zipfile
from collections.abc import Iterator
from pathlib import Path

import httpx
import yaml

from threatlens.config import settings
from threatlens.ingest import clean_stix_text, download, github_master_sha, pins, write_processed
from threatlens.schema import Document

_URL = "https://github.com/SigmaHQ/sigma/archive/refs/{kind}/{ref}.zip"
GIT_URL = "https://github.com/SigmaHQ/sigma"


def remote_version() -> str:
    return github_master_sha("SigmaHQ/sigma")


def _git_ref() -> str:
    return pins.SIGMA_TAG if pins.pinned() else "master"


def rule_to_doc(rule: dict, path: str, ref: str = "master") -> Document | None:
    if not isinstance(rule, dict) or "title" not in rule or "id" not in rule:
        return None
    tags = rule.get("tags", []) or []
    techniques = [
        t.split(".", 1)[1].upper() for t in tags if t.startswith("attack.t") and t[8:9].isdigit()
    ]
    logsource = rule.get("logsource", {}) or {}
    if not pins.pinned():
        techniques.sort()
        logsource = dict(sorted(logsource.items()))
    detection = yaml.safe_dump(
        rule.get("detection", {}), sort_keys=not pins.pinned(), allow_unicode=True
    )
    text = (
        f"Sigma rule: {rule['title']}\nLevel: {rule.get('level', '')}  "
        f"Status: {rule.get('status', '')}\n"
        f"Log source: {', '.join(f'{k}={v}' for k, v in logsource.items())}\n"
        f"ATT&CK: {', '.join(techniques)}\n\n{clean_stix_text(rule.get('description', ''))}\n\n"
        f"Detection logic:\n{detection}"
    )
    return Document(
        id=f"sigma:{rule['id']}",
        source="sigma",
        title=rule["title"],
        text=text,
        url=f"https://github.com/SigmaHQ/sigma/blob/{ref}/{path}",
        metadata={"techniques": techniques, "level": rule.get("level"), "logsource": logsource},
    )


def _from_zip(path: Path) -> Iterator[tuple[str, bytes]]:
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            # sigma-master/rules/**.yml -> rules/**.yml
            parts = name.split("/", 1)
            if len(parts) == 2:
                yield parts[1], z.read(name)


def _from_dir(root: Path) -> Iterator[tuple[str, bytes]]:
    for f in sorted((root / "rules").rglob("*.yml")):
        yield f.relative_to(root).as_posix(), f.read_bytes()


def _fetch(force: bool) -> Iterator[tuple[str, bytes]]:
    ref = _git_ref()
    url = _URL.format(kind="tags" if pins.pinned() else "heads", ref=ref)
    try:
        return _from_zip(download(url, settings.raw_dir / f"sigma-{ref}.zip", force=force))
    except httpx.HTTPError as e:
        print(f"[sigma] archive download failed ({e}); falling back to git clone")
    repo = settings.raw_dir / f"sigma-{ref}"
    if force or not (repo / "rules").is_dir():
        shutil.rmtree(repo, ignore_errors=True)
        subprocess.run(
            [
                "git",
                "-c",
                "advice.detachedHead=false",
                "clone",
                "-q",
                "--depth",
                "1",
                "--branch",
                ref,
                GIT_URL,
                str(repo),
            ],
            check=True,
        )
    return _from_dir(repo)


def parse_files(files: Iterator[tuple[str, bytes]], ref: str = "master") -> list[Document]:
    docs = []
    for path, data in files:
        # keep only the main rule set: rules/**.yml
        if not path.startswith("rules/") or not path.endswith(".yml"):
            continue
        try:
            rule = yaml.safe_load(data)
        except yaml.YAMLError:
            continue
        doc = rule_to_doc(rule, path, ref)
        if doc:
            docs.append(doc)
    return docs


def ingest(force: bool = False) -> int:
    return write_processed("sigma", parse_files(_fetch(force), _git_ref()))
