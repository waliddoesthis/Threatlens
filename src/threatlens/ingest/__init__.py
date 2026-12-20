"""Source-specific ingesters. Each exposes `ingest() -> int` writing data/processed/<source>.jsonl."""

import re
from pathlib import Path

import httpx

from threatlens.config import settings

USER_AGENT = "ThreatLens/0.1 (portfolio research project)"


def github_master_sha(repo: str) -> str:
    """Track what the live ingesters fetch without downloading a commit's full diff."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github.sha"}
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"
    response = httpx.get(
        f"https://api.github.com/repos/{repo}/commits/master", headers=headers, timeout=15
    )
    response.raise_for_status()
    sha = response.text.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError(f"Invalid commit SHA for {repo}")
    return sha


def download(url: str, dest: Path, *, force: bool = False) -> Path:
    """Download `url` to `dest` (cached unless force=True)."""
    if dest.exists() and not force:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    with httpx.stream(
        "GET", url, headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=120
    ) as r:
        r.raise_for_status()
        with dest.open("wb") as f:
            for chunk in r.iter_bytes():
                f.write(chunk)
    return dest


def processed_path(source: str) -> Path:
    return settings.processed_dir / f"{source}.jsonl"


_STIX_CITATION = re.compile(r"\s*\(Citation: [^)]*\)")
_MD_LINK = re.compile(r"\[([^\]]+)\]\((?:https?://)[^)]*\)")


def clean_stix_text(text: str) -> str:
    """Drop ATT&CK's "(Citation: Source)" markers and unwrap markdown links.

    Left in, small models copy "(Citation: TechNet PowerShell)" instead of citing [attack:T…],
    and "[PowerShell](https://…)" brackets look like citations to the parser.
    """
    return _MD_LINK.sub(r"\1", _STIX_CITATION.sub("", text))
