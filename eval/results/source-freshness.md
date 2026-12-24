# Source freshness check · 2026-12-24 UTC

FastAPI TestClient called `GET /sources` with `INDEX_PATH=data/live/index`.
Streamlit AppTest read the same corpus in-process. Both used the existing files
without fetching upstream data or rebuilding an index.

| Source | Documents | Last confirmed (UTC) | Last document change (UTC) | Age (days) | Status |
|---|---:|---|---|---:|---|
| KEV | 1,867 | 17:33:48 | 17:14:11 | 0 | unchanged |
| ATT&CK | 750 | 17:33:48 | 17:14:11 | 0 | unchanged |
| Sigma | 3,163 | 17:33:48 | 17:14:11 | 0 | unchanged |
| CERT-FR | 46 | 17:33:48 | 17:14:11 | 0 | unchanged |

All times are on December 24. The legacy manifest records the successful
check. The initial import report `changes/2026-12-24T171411.json` supplies
the document change times. These measure changes to the local corpus.

With `INDEX_PATH=data/index`, the sidebar displayed the four benchmark versions
and zero warnings. Both pinned messages matched commit `c27e49e` with and
without retrieved context.

Offline fixtures simulated eight daily failures after a successful check.
Both failure cases (a failed version probe with successful fallback ingestion,
and a failed ingestion after a successful probe) retained the original
confirmation. The stale flag was false on day 7 and true on day 8.
