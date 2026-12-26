# Frozen corpus comparison

Snapshot `live-eval-2026-12-24`, checked 2026-12-24T19:13:57.484794+00:00. Question preview seed 42. Scores use full gold sets on both indexes.

## Coverage on template-generated questions

Only 15 of 227 questions had any pinned gold, all descriptions. The remaining 212 received zero for every pinned metric without a search. The live run searched every question. Coverage includes changes in document availability. It cannot establish that the retrieval algorithm improved.

Exact questions name the ID. Descriptions use product and weakness templates, with French wording for CERT-FR. Matching records from either corpus count as gold. The descriptive questions test retrieval without direct ID lookup.

- kev had 94 live-only documents. Excluded 23 descriptions (5 no specific product, 2 too broad (more than five matches), 8 duplicate product and type, 8 no clear vulnerability type).
- certfr had 40 live-only documents. Excluded 18 descriptions (15 no specific product, 3 no clear vulnerability type).

All intervals are paired 95% percentile bootstrap intervals for live minus pinned over 2,000 question resamples with seed 42. Full precision and other metrics are in [the JSON report](freshness.json).

### exact_id

| Mode | n | Pinned R@5 | Live R@5 | Difference | 95% CI | Includes zero |
|---|---:|---:|---:|---:|---|---|
| bm25 | 134 | 0.000 | 0.925 | +0.925 | +0.873 to +0.963 | no |
| hybrid+rerank+rrf | 134 | 0.000 | 0.985 | +0.985 | +0.963 to +1.000 | no |
| graph+translate | 134 | 0.000 | 1.000 | +1.000 | +1.000 to +1.000 | no |

### exact_id / kev

| Mode | n | Pinned R@5 | Live R@5 | Difference | 95% CI | Includes zero |
|---|---:|---:|---:|---:|---|---|
| bm25 | 94 | 0.000 | 1.000 | +1.000 | +1.000 to +1.000 | no |
| hybrid+rerank+rrf | 94 | 0.000 | 1.000 | +1.000 | +1.000 to +1.000 | no |
| graph+translate | 94 | 0.000 | 1.000 | +1.000 | +1.000 to +1.000 | no |

### exact_id / certfr

| Mode | n | Pinned R@5 | Live R@5 | Difference | 95% CI | Includes zero |
|---|---:|---:|---:|---:|---|---|
| bm25 | 40 | 0.000 | 0.750 | +0.750 | +0.600 to +0.875 | no |
| hybrid+rerank+rrf | 40 | 0.000 | 0.950 | +0.950 | +0.875 to +1.000 | no |
| graph+translate | 40 | 0.000 | 1.000 | +1.000 | +1.000 to +1.000 | no |

### description

| Mode | n | Pinned R@5 | Live R@5 | Difference | 95% CI | Includes zero |
|---|---:|---:|---:|---:|---|---|
| bm25 | 93 | 0.082 | 0.954 | +0.872 | +0.810 to +0.929 | no |
| hybrid+rerank+rrf | 93 | 0.082 | 0.968 | +0.885 | +0.829 to +0.939 | no |
| graph+translate | 93 | 0.082 | 0.968 | +0.885 | +0.829 to +0.939 | no |

### description / kev

| Mode | n | Pinned R@5 | Live R@5 | Difference | 95% CI | Includes zero |
|---|---:|---:|---:|---:|---|---|
| bm25 | 71 | 0.075 | 0.973 | +0.898 | +0.835 to +0.953 | no |
| hybrid+rerank+rrf | 71 | 0.075 | 0.991 | +0.915 | +0.860 to +0.962 | no |
| graph+translate | 71 | 0.075 | 0.991 | +0.915 | +0.860 to +0.962 | no |

### description / certfr

| Mode | n | Pinned R@5 | Live R@5 | Difference | 95% CI | Includes zero |
|---|---:|---:|---:|---:|---|---|
| bm25 | 22 | 0.106 | 0.894 | +0.788 | +0.606 to +0.955 | no |
| hybrid+rerank+rrf | 22 | 0.106 | 0.894 | +0.788 | +0.606 to +0.955 | no |
| graph+translate | 22 | 0.106 | 0.894 | +0.788 | +0.606 to +0.955 | no |

## Original 117 questions

The pinned scores come from [the saved Qdrant run](retrieval-step1-comparison.json). The chunk hash, question order and published means were verified. The live run used all seven modes. A difference is not shown when the interval includes zero. This does not establish equivalence.

| Mode | n | Pinned R@5 | Live R@5 | Difference | 95% CI | Includes zero |
|---|---:|---:|---:|---:|---|---|
| bm25 | 117 | 0.746 | 0.738 | -0.009 | -0.026 to +0.000 | yes |
| dense | 117 | 0.875 | 0.869 | -0.006 | -0.026 to +0.009 | yes |
| hybrid | 117 | 0.887 | 0.882 | -0.006 | -0.026 to +0.009 | yes |
| hybrid+rerank | 117 | 0.845 | 0.842 | -0.003 | -0.034 to +0.028 | yes |
| hybrid+rerank+rrf | 117 | 0.905 | 0.893 | -0.011 | -0.043 to +0.011 | yes |
| graph | 117 | 0.900 | 0.880 | -0.020 | -0.054 to +0.009 | yes |
| graph+translate | 117 | 0.943 | 0.923 | -0.020 | -0.054 to +0.009 | yes |

## Update timing

The [recorded full live rebuild after shutdown](../../docs/ROADMAP.md) took 642.72 s for 6,224 chunks. Its immediate unchanged repeat took 3.48 s.
**Daily update with document changes — timing pending.** The live logs show no successful update with document changes.

## Frozen source versions

- attack `136ba750978a18886b2b64903ee4190d8472b910` (750 documents)
- kev `2026.12.23` (1,867 documents)
- sigma `7e5653f48a85fd2e12f79f2ead7451776e49dce0` (3,163 documents)
- certfr `CERTFR-2026-AVI-1753 Thu, 24 Dec 2026 00:00:00 +0000` (46 documents)
