"""CISA Known Exploited Vulnerabilities catalog."""

import json
import re

import httpx

from threatlens.config import settings
from threatlens.ingest import USER_AGENT, download, pins, write_processed
from threatlens.schema import Document

URL = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
# Official CISA mirror on GitHub, used if cisa.gov refuses the request
MIRROR = (
    "https://raw.githubusercontent.com/cisagov/kev-data/{ref}/known_exploited_vulnerabilities.json"
)


def head_validator() -> str | None:
    """A matching validator can save a lookup, a new one cannot prove a catalog change."""
    r = httpx.head(URL, headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=15)
    if r.status_code in (405, 501):
        return None
    r.raise_for_status()
    for key in ("ETag", "Last-Modified"):
        if value := r.headers.get(key):
            return f"{key}: {value}"
    return None


def remote_version() -> str:
    """Read only the catalog header, even if the CDN ignores the Range request."""
    headers = {"User-Agent": USER_AGENT, "Range": "bytes=0-4095", "Accept-Encoding": "identity"}
    with httpx.stream("GET", URL, headers=headers, follow_redirects=True, timeout=15) as r:
        r.raise_for_status()
        header = next(r.iter_bytes(chunk_size=4096), b"").split(b'"vulnerabilities"', 1)[0]
    match = re.search(rb'"catalogVersion"\s*:\s*"([^"]+)"', header)
    if not match or not (version := match[1].decode().strip()):
        raise ValueError("Missing KEV catalogVersion")
    return version


def downloaded_version() -> str | None:
    """Attribute processed documents to the catalog actually downloaded."""
    path = settings.raw_dir / "kev.json"
    return json.loads(path.read_text(encoding="utf-8")).get("catalogVersion")


def parse(catalog: dict) -> list[Document]:
    docs = []
    for v in catalog.get("vulnerabilities", []):
        cve = v["cveID"]
        cwes = v.get("cwes") or []
        if not pins.pinned():
            cwes = sorted(cwes)
        text = (
            f"{cve} — {v.get('vulnerabilityName', '')}\n"
            f"Vendor/product: {v.get('vendorProject', '')} {v.get('product', '')}\n"
            f"KNOWN EXPLOITED IN THE WILD (CISA KEV), added {v.get('dateAdded', '')}.\n"
            f"Known ransomware use: {v.get('knownRansomwareCampaignUse', 'Unknown')}\n"
            f"CWE: {', '.join(cwes)}\n\n"
            f"{v.get('shortDescription', '')}\n\nRequired action: {v.get('requiredAction', '')}"
        )
        docs.append(
            Document(
                id=f"kev:{cve}",
                source="kev",
                title=f"{cve} {v.get('vulnerabilityName', '')}",
                text=text,
                url=f"https://nvd.nist.gov/vuln/detail/{cve}",
                metadata={
                    "cve": cve,
                    "vendor": v.get("vendorProject"),
                    "product": v.get("product"),
                    "date_added": v.get("dateAdded"),
                    "ransomware": v.get("knownRansomwareCampaignUse"),
                },
            )
        )
    return docs


def ingest(force: bool = False) -> int:
    if pins.pinned():
        # cisa.gov only serves today's catalog; the mirror's git history gives a fixed snapshot
        dest = settings.raw_dir / f"kev-{pins.ref('kev')}.json"
        raw = download(MIRROR.format(ref=pins.KEV_COMMIT), dest, force=force)
        docs = parse(json.loads(raw.read_text(encoding="utf-8")))
        return write_processed("kev", docs)
    dest = settings.raw_dir / "kev.json"
    try:
        raw = download(URL, dest, force=force)
    except httpx.HTTPError as e:
        print(f"[kev] cisa.gov failed ({e}); using GitHub mirror")
        raw = download(MIRROR.format(ref="main"), dest, force=True)
    return write_processed("kev", parse(json.loads(raw.read_text(encoding="utf-8"))))
