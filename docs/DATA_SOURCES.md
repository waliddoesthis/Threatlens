# Data sources

All public. Check each licence before redistributing data; the repo ships **code to download**, not the data.

| Source | What | URL | Format | Licence / terms |
|---|---|---|---|---|
| MITRE ATT&CK Enterprise | techniques, sub-techniques, mitigations, groups | https://raw.githubusercontent.com/mitre/cti/master/enterprise-attack/enterprise-attack.json | STIX 2.1 JSON | ATT&CK Terms of Use (free, attribution) |
| CISA KEV | CVEs known to be exploited in the wild | https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json (mirror: github.com/cisagov/kev-data) | JSON | US Gov public domain |
| NVD | CVE descriptions, CVSS, CWE | https://services.nvd.nist.gov/rest/json/cves/2.0 | JSON API (rate-limited; API key recommended) | public, NVD terms |
| SigmaHQ | detection rules (YAML) | https://github.com/SigmaHQ/sigma (archive of `master`) | YAML | Detection Rule License (DRL) 1.1 |
| CERT-FR | French security advisories (avis, alertes) | https://cert.cyber.gouv.fr/feed/ (formerly www.cert.ssi.gouv.fr) | RSS | Licence Ouverte / Etalab |

## Live update version checks

Use `make update` from the repository root to refresh the live corpus and its index.
The target sets the two live settings for this command. In PowerShell without Make,
run the same command in a shell configured for the live corpus.

```powershell
$env:DATA_DIR = 'data/live'
$env:DATA_PIN = 'latest'
python -m threatlens.update
```

Leave `INDEX_PATH` unset in the environment and in `.env`. Before making requests or
writing files, the updater rejects a different directory, pinned mode, any index
override, or an index resolving into the pinned `data/index/` tree.

The first run builds `data/live/index/` in full. Subsequent runs apply non-empty
document changes incrementally. An incomplete index triggers a full recovery build.
If a source fails, other sources still run and the command exits with an error.
Each summary shows document count, additions (+), edits (~), removals (-) and version.

`data/live/manifest.json` records the UTC `last_checked_at` on every run. Each entry
in `sources` identifies the last ingestion date, version and check status. A failed
check is distinct from a successful unchanged check. The processed manifest remains
the record of successful ingestions. When nothing changes, the updater skips the
build and leaves `built_at` alone.

The updater holds `data/live/update.lock` through the entire run. An abandoned marker
older than two hours can be reclaimed. The API can read the live index using
`INDEX_PATH=data/live/index` in a separate process. Use one live API worker with
embedded Qdrant. During an index write, retry requests that report an unavailable
index. The next request after a build reloads the graph and retriever automatically.

### Check without updating

Run `python -m threatlens.ingest.run --check` to compare the selected corpus's stored
references with upstream, even in pinned mode. Add `--only attack kev` to limit the check.
It reads version information over the network without invoking ingesters, downloading
archives or full catalogs, or writing to disk. Each row ends with `changed`, `unchanged`
or `unknown`. A readable remote version with no stored reference counts as changed.
The summary counts each selected source once. Unreadable versions count toward the
total but never toward the number changed. Probe errors go to standard error.

For ATT&CK and Sigma, the probe requests just the `master` commit SHA. Anonymous requests
work. Optionally set `GITHUB_TOKEN` for GitHub API calls. The source licences above still
apply to the downloaded corpus.

| Source | GitHub API endpoint | Format | Terms |
|---|---|---|---|
| MITRE ATT&CK | https://api.github.com/repos/mitre/cti/commits/master | SHA (`application/vnd.github.sha`) | GitHub API Terms |
| SigmaHQ | https://api.github.com/repos/SigmaHQ/sigma/commits/master | SHA (`application/vnd.github.sha`) | GitHub API Terms |

- **KEV** uses `catalogVersion`. If HEAD returns a matching ETag or Last-Modified,
  reuse the verified version. Otherwise read up to 4 KiB of the catalog header to check
  the version. An ETag change alone can leave the catalog unchanged.
- **CERT-FR** reads the RSS feed to find the newest item ID and date. The check fetches
  no individual advisory pages. In both modes the corpus combines pinned advisories,
  the local archive and rolling RSS.

For live ingestion, set `DATA_DIR=data/live` and `DATA_PIN=latest`, unset `INDEX_PATH`,
then run `python -m threatlens.ingest.run`. The runner skips unchanged sources whose
processed file exists. A changed or unavailable version triggers a fresh download.
`--force` refreshes even unchanged sources. The manifest in `data/live/processed/` stores
the successful version in `ref`, or `unknown` when it could not be established.
If ingestion fails, the previous entry stays intact and the other sources continue.

### Document changes

After at least one successful live ingestion, the runner writes
`DATA_DIR/changes/YYYY-MM-DDTHHMMSS.json` in UTC. Runs in the same second get suffixes
such as `_001`. Each refreshed source has sorted `added`, `changed` and `removed` ID lists.
The first ingestion lists all IDs as added. A forced refresh of identical data produces
three empty lists. Skipped and failed sources are absent. A check or an entirely skipped
run creates no report. These reports do not modify the index.

## Pinned versions
`make ingest` fetches fixed versions so a benchmark number can be reproduced later; they live in `src/threatlens/ingest/pins.py`. `DATA_PIN=latest` tracks upstream instead (fresh demo corpus). Each ingest writes `data/processed/manifest.json` (version, document count, hash per source), and the index and the eval reports copy it.

| Source | Pinned to | With `DATA_PIN=latest` |
|---|---|---|
| MITRE ATT&CK | release tag `ATT&CK-v20.1` of github.com/mitre/cti | `master` |
| CISA KEV | commit `2db0708eb3cd` (2026-11-10) of github.com/cisagov/kev-data | live cisa.gov feed |
| SigmaHQ | release tag `r2026-07-01` | `master` |
| CERT-FR | RSS feed (rolling, ~40 items) + the advisories listed in `CERTFR_PINNED`, fetched by reference from `https://www.cert.cyber.gouv.fr/<avis\|alerte\|cti>/<ref>/` (`/json/` when it exists) + everything an earlier ingest already stored | same |

## Evaluation and training sources (never indexed)
| Source | What | URL | Licence |
|---|---|---|---|
| Atomic Red Team | command lines labelled with the ATT&CK technique they exercise; `eval/build_alert_questions.py` turns them into `eval/questions_alerts.jsonl` (built from commit `a0e3f9bc`, 2026-11-06). The other tests of the same commit are the training pairs of the fine-tuned encoder (`train/build_pairs.py`): the 107 benchmark tests and near-copies of them are excluded | https://github.com/redcanaryco/atomic-red-team | MIT |

Optional later: FIRST EPSS scores (https://api.first.org/data/v1/epss) for exploit probability; MITRE CAPEC; ANSSI guides.

## Record schema (data/processed/*.jsonl)
```json
{"id": "attack:T1059.001", "source": "attack", "title": "PowerShell",
 "text": "...", "url": "https://attack.mitre.org/techniques/T1059/001/",
 "metadata": {"tactics": ["execution"], "platforms": ["Windows"]}}
```
