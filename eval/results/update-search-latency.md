# Local Qdrant search during live updates

On 2026-12-24, reopening local Qdrant for every hybrid search added a median
713.3 ms per question (paired 95% bootstrap interval 659.4 to 734.1 ms).
The updater now requests the store only when it needs to build. The reader keeps
the encoder and store warm between searches and releases the store after any
in-flight search finishes.

| Store lifetime | Median (ms) | p95 (ms) | Mean (ms) | Median paired difference vs open, ms (95% interval) |
|---|---:|---:|---:|---:|
| Kept open | 59.0 | 78.4 | 61.5 | — |
| Reopened per search | 772.7 | 860.7 | 765.5 | +713.3 (+659.4 to +734.1) |
| Released on build request | 56.9 | 67.9 | 56.5 | −2.3 (−7.2 to −0.5) |

## Method

- Used an isolated copy of the 6,133-chunk pinned Qdrant index under a temporary
  `data/live/index` directory. Ran on Windows with the cached BGE small English
  v1.5 model on CPU, six OpenMP and MKL threads and one OpenBLAS thread.
- Selected every fourth question from the 117-question set starting with q001.
  The three runs returned the same 30 ordered chunk IDs for every question.
- Timed `HybridRetriever.search(question, k=30, mode="hybrid")` with
  `time.perf_counter()` after one warm-up per mode. This includes query encoding,
  BM25, dense retrieval and fusion. It excludes reranking, translation and generation.
- The open and reopen measurements ran sequentially in the same process. The
  handoff measurement ran in a fresh process after the code change. The small
  difference between the two warm runs may reflect run order or system load.
  The first query after a build still pays the cost of reopening the store.
- Computed p95 with inclusive linear interpolation. Resampled the 30 paired
  differences 10,000 times with replacement using Python random seed 137 and
  took the 2.5th and 97.5th percentiles of the sample medians.
- In a separate handoff check the reader released its open store on a build
  request. Another process opened all 6,133 records, closed the store, and the
  original reader searched again.

[Per-question measurements](update-search-latency.csv)

## Live update verification

The initial fetch recorded 750 ATT&CK, 1,867 KEV, 3,163 Sigma and 46 CERT-FR
documents. A PC shutdown interrupted the first build after ingestion. The live
index retained `complete: false`. After confirming both OS locks were free and
releasing the abandoned markers, we ran `python -m threatlens.update` twice with
`DATA_DIR=data/live`, `DATA_PIN=latest`, no `INDEX_PATH` and four CPU threads.
Each measurement covers a separate Python process from launch to exit.

| Run | Wall time | Documents changed | Chunks embedded | Last check (UTC) |
|---|---:|---:|---:|---|
| Full recovery from existing processed documents | 642.72 s | 0 | 6,224 | 17:23:07 |
| Immediate repeat | 3.48 s | 0 | 0 | 17:33:48 |

Both processes exited successfully. The recovery time excludes the initial downloads.
Only `data/live/manifest.json` changed in the repeat run, verified by comparing
file hashes and modification times. The live index retained the same `built_at`.
All 6,224 Qdrant chunk IDs and content hashes matched the live chunk file. All 19
files in the pinned processed corpus and index retained their original SHA-256 hashes.
