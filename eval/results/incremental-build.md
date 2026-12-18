# Incremental index builds on local Qdrant

On 2026-12-18, the unchanged build embedded **zero of 6,133 chunks**. The build after
50 document edits embedded exactly the 50 affected chunks.

| Build | Wall time | Embedded | Added | Changed | Deleted |
|---|---:|---:|---:|---:|---:|
| Full, empty index | 423.58 s | 6,133 | 6,133 | 0 | 0 |
| Incremental, unchanged | 2.89 s | 0 | 0 | 0 | 0 |
| Incremental, 50 edited KEV documents | 19.47 s | 50 | 0 | 50 | 0 |

## Measurement

Each row is one fresh Python process on Windows, timed from launch to exit with
`time.perf_counter()`. Times include interpreter startup, loading the encoder when needed,
writing the store, rebuilding BM25 and `chunks.jsonl`, and closing the store. Copying inputs,
editing documents and verifying results ran outside the timed interval. These are individual
observations on this machine.

- Local Qdrant, cached `BAAI/bge-small-en-v1.5`, CPU PyTorch 2.15.0, six OpenMP and MKL
  threads, one OpenBLAS thread, 220-word chunks with 40 words of overlap.
- The isolated `DATA_DIR` contained a copy of the processed documents. `INDEX_PATH` pointed
  at an initially absent index under that temporary directory. The copy held 750 ATT&CK,
  1,773 KEV, 3,142 Sigma and 85 CERT-FR documents.
- Run `python -m threatlens.index.build` once, then
  `python -m threatlens.index.build --incremental` with that same configuration.
  In the copied `kev.jsonl`, append ` Isolated benchmark edit.` to the text of the first
  50 documents containing at most 210 words. Repeat the incremental command.

## Verification

After each process exited, the store was reopened and all 6,133 chunk ids and content
hashes were checked against the encoder inputs. The unchanged run preserved the exact bytes
of both sparse files. The final run changed only the intended 50 content hashes. All three
runs ended with `complete` set to true. SHA-256 checks confirmed all 19 original files under
`data/processed/` and `data/index/` were unchanged.

[Run metadata and timings](incremental-build.json) include the edited chunk ids and file hashes.
