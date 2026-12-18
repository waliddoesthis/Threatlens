# Dense store migration • 117-question retrieval comparison

Both stores ran all seven modes on the same 117 questions. Changes are new minus reference, in score units. All intervals are pointwise 95% percentile bootstrap intervals over 2,000 resamples of questions with seed 0, using `eval/metrics.py`. Zero endpoints count as included.

## Results

- 28/28 new Recall@5 and MRR@10 estimates fall inside the corresponding historical intervals.
- 28/28 differences from the fixed historical scores include zero on these two metrics (56/56 across all four).
- 28/28 paired differences from the original implementation include zero on these two metrics (56/56 across all four).

An interval containing zero means a difference is not shown. It does not establish equivalence.

## How to read the comparisons

- **Historical reference.** The saved report (`git show 5c00b10:eval/results/retrieval.md`) included 46 CERT-FR documents. The local archive includes 85, for 6,133 chunks in both new runs. The other three sources have the same versions and counts. The historical JSON preserves means and intervals, without per-question scores. The fixed-reference intervals resample only the new scores and subtract the unrounded saved mean. A paired interval against the exact historical run is unavailable. The historical report supplies intervals for Recall@5 and MRR@10 only.
- **Paired comparison.** The pre-migration Qdrant index and code (092282f) were preserved before rebuilding. The replay uses the same chunk file as the new runs, verified by SHA-256. It reuses Qdrant translations and cached cross-encoder scores for identical query and passage pairs. Each resample draws the same question ids for both runs. The built-in comparison against hybrid in the evaluation reports answers a different question.
- **Artifacts.** [Qdrant](retrieval.md), [Chroma](retrieval-chroma.md), [per-question scores and full-precision differences](retrieval-step1-comparison.json).

## Questions with a changed score versus the original implementation

Each count compares the individual question score, before averaging. A change can affect several metrics.

| Store | Mode | Recall@5 | MRR@10 | Recall@10 | nDCG@10 | Question ids (any metric) |
| --- | --- | --- | --- | --- | --- | --- |
| Chroma | dense | 1 | 0 | 1 | 1 | q104 |
| Chroma | hybrid | 0 | 2 | 0 | 3 | q004, q099, q104 |
| Chroma | hybrid+rerank | 0 | 1 | 0 | 1 | q022 |
| Chroma | hybrid+rerank+rrf | 1 | 4 | 1 | 4 | q004, q019, q022, q077 |
| Chroma | graph | 1 | 4 | 1 | 4 | q004, q019, q022, q077 |
| Chroma | graph+translate | 2 | 6 | 2 | 6 | q004, q019, q022, q077, q115, q117 |

Qdrant reproduced every pre-migration question score on the current corpus. Its paired intervals are all [0, 0].

Both runs produced identical translations for the 8 questions flagged as French.

## Recall@5

### Scores and 95% intervals

| Mode | Saved baseline | Qdrant | Chroma |
| --- | --- | --- | --- |
| bm25 | 0.7464 [0.665, 0.821] | 0.7464 [0.6652, 0.8205] | 0.7464 [0.6652, 0.8205] |
| dense | 0.8746 [0.813, 0.929] | 0.8746 [0.8134, 0.9288] | 0.8704 [0.8091, 0.9245] |
| hybrid | 0.8875 [0.825, 0.943] | 0.8875 [0.8248, 0.9430] | 0.8875 [0.8248, 0.9430] |
| hybrid+rerank | 0.8447 [0.778, 0.906] | 0.8447 [0.7778, 0.9060] | 0.8447 [0.7778, 0.9060] |
| hybrid+rerank+rrf | 0.9046 [0.848, 0.956] | 0.9046 [0.8476, 0.9558] | 0.8960 [0.8376, 0.9487] |
| graph | 0.9003 [0.843, 0.952] | 0.9003 [0.8433, 0.9516] | 0.8917 [0.8319, 0.9459] |
| graph+translate | 0.9430 [0.900, 0.983] | 0.9430 [0.9003, 0.9829] | 0.9259 [0.8775, 0.9687] |

### Change from the fixed historical score

| Mode | Qdrant Δ [95% CI] | Chroma Δ [95% CI] |
| --- | --- | --- |
| bm25 | 0 [-0.08120, +0.07407] | 0 [-0.08120, +0.07407] |
| dense | 0 [-0.06125, +0.05413] | -0.00427 [-0.06553, +0.04986] |
| hybrid | 0 [-0.06268, +0.05556] | 0 [-0.06268, +0.05556] |
| hybrid+rerank | 0 [-0.06695, +0.06125] | 0 [-0.06695, +0.06125] |
| hybrid+rerank+rrf | 0 [-0.05698, +0.05128] | -0.00855 [-0.06695, +0.04416] |
| graph | 0 [-0.05698, +0.05128] | -0.00855 [-0.06838, +0.04558] |
| graph+translate | 0 [-0.04274, +0.03989] | -0.01709 [-0.06553, +0.02564] |

### Paired change from the original implementation on the current corpus

| Mode | Original Qdrant [95% CI] | Qdrant Δ [95% CI] | Chroma Δ [95% CI] |
| --- | --- | --- | --- |
| bm25 | 0.7464 [0.6652, 0.8205] | 0 [0, 0] | 0 [0, 0] |
| dense | 0.8746 [0.8134, 0.9288] | 0 [0, 0] | -0.00427 [-0.01282, 0] |
| hybrid | 0.8875 [0.8248, 0.9430] | 0 [0, 0] | 0 [0, 0] |
| hybrid+rerank | 0.8447 [0.7778, 0.9060] | 0 [0, 0] | 0 [0, 0] |
| hybrid+rerank+rrf | 0.9046 [0.8476, 0.9558] | 0 [0, 0] | -0.00855 [-0.02564, 0] |
| graph | 0.9003 [0.8433, 0.9516] | 0 [0, 0] | -0.00855 [-0.02564, 0] |
| graph+translate | 0.9430 [0.9003, 0.9829] | 0 [0, 0] | -0.01709 [-0.04274, 0] |

## MRR@10

### Scores and 95% intervals

| Mode | Saved baseline | Qdrant | Chroma |
| --- | --- | --- | --- |
| bm25 | 0.6182 [0.543, 0.690] | 0.6125 [0.5362, 0.6844] | 0.6125 [0.5362, 0.6844] |
| dense | 0.7340 [0.665, 0.798] | 0.7297 [0.6585, 0.7934] | 0.7297 [0.6585, 0.7934] |
| hybrid | 0.7285 [0.664, 0.792] | 0.7227 [0.6588, 0.7870] | 0.7268 [0.6633, 0.7911] |
| hybrid+rerank | 0.7112 [0.645, 0.781] | 0.7069 [0.6406, 0.7754] | 0.7070 [0.6407, 0.7756] |
| hybrid+rerank+rrf | 0.7411 [0.678, 0.805] | 0.7370 [0.6736, 0.8019] | 0.7398 [0.6752, 0.8039] |
| graph | 0.7233 [0.660, 0.788] | 0.7192 [0.6558, 0.7855] | 0.7219 [0.6579, 0.7881] |
| graph+translate | 0.7393 [0.683, 0.799] | 0.7345 [0.6776, 0.7949] | 0.7369 [0.6782, 0.7984] |

### Change from the fixed historical score

| Mode | Qdrant Δ [95% CI] | Chroma Δ [95% CI] |
| --- | --- | --- |
| bm25 | -0.00570 [-0.08203, +0.06616] | -0.00570 [-0.08203, +0.06616] |
| dense | -0.00427 [-0.07557, +0.05940] | -0.00427 [-0.07557, +0.05940] |
| hybrid | -0.00579 [-0.06975, +0.05845] | -0.00172 [-0.06528, +0.06257] |
| hybrid+rerank | -0.00427 [-0.07062, +0.06416] | -0.00418 [-0.07050, +0.06435] |
| hybrid+rerank+rrf | -0.00407 [-0.06753, +0.06082] | -0.00135 [-0.06594, +0.06282] |
| graph | -0.00407 [-0.06746, +0.06217] | -0.00135 [-0.06545, +0.06475] |
| graph+translate | -0.00478 [-0.06169, +0.05562] | -0.00235 [-0.06104, +0.05918] |

### Paired change from the original implementation on the current corpus

| Mode | Original Qdrant [95% CI] | Qdrant Δ [95% CI] | Chroma Δ [95% CI] |
| --- | --- | --- | --- |
| bm25 | 0.6125 [0.5362, 0.6844] | 0 [0, 0] | 0 [0, 0] |
| dense | 0.7297 [0.6585, 0.7934] | 0 [0, 0] | 0 [0, 0] |
| hybrid | 0.7227 [0.6588, 0.7870] | 0 [0, 0] | +0.00407 [-0.00061, +0.01282] |
| hybrid+rerank | 0.7069 [0.6406, 0.7754] | 0 [0, 0] | +0.00009 [0, +0.00028] |
| hybrid+rerank+rrf | 0.7370 [0.6736, 0.8019] | 0 [0, 0] | +0.00272 [-0.00328, +0.01233] |
| graph | 0.7192 [0.6558, 0.7855] | 0 [0, 0] | +0.00272 [-0.00328, +0.01233] |
| graph+translate | 0.7345 [0.6776, 0.7949] | 0 [0, 0] | +0.00243 [-0.00533, +0.01269] |

## Recall@10

### Scores and 95% intervals

| Mode | Saved baseline | Qdrant | Chroma |
| --- | --- | --- | --- |
| bm25 | 0.8490 | 0.8490 [0.7835, 0.9103] | 0.8490 [0.7835, 0.9103] |
| dense | 0.9003 | 0.9003 [0.8433, 0.9487] | 0.8960 [0.8376, 0.9444] |
| hybrid | 0.9302 | 0.9302 [0.8832, 0.9701] | 0.9302 [0.8832, 0.9701] |
| hybrid+rerank | 0.9131 | 0.9131 [0.8604, 0.9601] | 0.9131 [0.8604, 0.9601] |
| hybrid+rerank+rrf | 0.9302 | 0.9302 [0.8832, 0.9701] | 0.9217 [0.8718, 0.9658] |
| graph | 0.9345 | 0.9345 [0.8889, 0.9744] | 0.9259 [0.8775, 0.9687] |
| graph+translate | 0.9772 | 0.9772 [0.9487, 1.0000] | 0.9601 [0.9231, 0.9915] |

### Change from the fixed historical score

| Mode | Qdrant Δ [95% CI] | Chroma Δ [95% CI] |
| --- | --- | --- |
| bm25 | 0 [-0.06553, +0.06125] | 0 [-0.06553, +0.06125] |
| dense | 0 [-0.05698, +0.04843] | -0.00427 [-0.06268, +0.04416] |
| hybrid | 0 [-0.04701, +0.03989] | 0 [-0.04701, +0.03989] |
| hybrid+rerank | 0 [-0.05271, +0.04701] | 0 [-0.05271, +0.04701] |
| hybrid+rerank+rrf | 0 [-0.04701, +0.03989] | -0.00855 [-0.05840, +0.03561] |
| graph | 0 [-0.04558, +0.03989] | -0.00855 [-0.05698, +0.03419] |
| graph+translate | 0 [-0.02849, +0.02279] | -0.01709 [-0.05413, +0.01425] |

### Paired change from the original implementation on the current corpus

| Mode | Original Qdrant [95% CI] | Qdrant Δ [95% CI] | Chroma Δ [95% CI] |
| --- | --- | --- | --- |
| bm25 | 0.8490 [0.7835, 0.9103] | 0 [0, 0] | 0 [0, 0] |
| dense | 0.9003 [0.8433, 0.9487] | 0 [0, 0] | -0.00427 [-0.01282, 0] |
| hybrid | 0.9302 [0.8832, 0.9701] | 0 [0, 0] | 0 [0, 0] |
| hybrid+rerank | 0.9131 [0.8604, 0.9601] | 0 [0, 0] | 0 [0, 0] |
| hybrid+rerank+rrf | 0.9302 [0.8832, 0.9701] | 0 [0, 0] | -0.00855 [-0.02564, 0] |
| graph | 0.9345 [0.8889, 0.9744] | 0 [0, 0] | -0.00855 [-0.02564, 0] |
| graph+translate | 0.9772 [0.9487, 1.0000] | 0 [0, 0] | -0.01709 [-0.04274, 0] |

## nDCG@10

### Scores and 95% intervals

| Mode | Saved baseline | Qdrant | Chroma |
| --- | --- | --- | --- |
| bm25 | 0.6695 | 0.6650 [0.5971, 0.7302] | 0.6650 [0.5971, 0.7302] |
| dense | 0.7676 | 0.7645 [0.7027, 0.8210] | 0.7611 [0.6991, 0.8174] |
| hybrid | 0.7736 | 0.7693 [0.7130, 0.8240] | 0.7693 [0.7133, 0.8234] |
| hybrid+rerank | 0.7540 | 0.7508 [0.6906, 0.8097] | 0.7509 [0.6909, 0.8099] |
| hybrid+rerank+rrf | 0.7830 | 0.7801 [0.7242, 0.8332] | 0.7801 [0.7231, 0.8345] |
| graph | 0.7715 | 0.7686 [0.7137, 0.8218] | 0.7686 [0.7125, 0.8226] |
| graph+translate | 0.7942 | 0.7906 [0.7452, 0.8366] | 0.7884 [0.7417, 0.8374] |

### Change from the fixed historical score

| Mode | Qdrant Δ [95% CI] | Chroma Δ [95% CI] |
| --- | --- | --- |
| bm25 | -0.00454 [-0.07245, +0.06067] | -0.00454 [-0.07245, +0.06067] |
| dense | -0.00315 [-0.06488, +0.05344] | -0.00646 [-0.06854, +0.04975] |
| hybrid | -0.00438 [-0.06059, +0.05032] | -0.00437 [-0.06037, +0.04974] |
| hybrid+rerank | -0.00315 [-0.06339, +0.05574] | -0.00305 [-0.06308, +0.05594] |
| hybrid+rerank+rrf | -0.00296 [-0.05889, +0.05019] | -0.00296 [-0.05990, +0.05145] |
| graph | -0.00296 [-0.05783, +0.05031] | -0.00296 [-0.05902, +0.05111] |
| graph+translate | -0.00355 [-0.04900, +0.04247] | -0.00574 [-0.05245, +0.04319] |

### Paired change from the original implementation on the current corpus

| Mode | Original Qdrant [95% CI] | Qdrant Δ [95% CI] | Chroma Δ [95% CI] |
| --- | --- | --- | --- |
| bm25 | 0.6650 [0.5971, 0.7302] | 0 [0, 0] | 0 [0, 0] |
| dense | 0.7645 [0.7027, 0.8210] | 0 [0, 0] | -0.00331 [-0.00992, 0] |
| hybrid | 0.7693 [0.7130, 0.8240] | 0 [0, 0] | +0.00001 [-0.00384, +0.00444] |
| hybrid+rerank | 0.7508 [0.6906, 0.8097] | 0 [0, 0] | +0.00010 [0, +0.00031] |
| hybrid+rerank+rrf | 0.7801 [0.7242, 0.8332] | 0 [0, 0] | 0 [-0.00815, +0.00894] |
| graph | 0.7686 [0.7137, 0.8218] | 0 [0, 0] | 0 [-0.00815, +0.00894] |
| graph+translate | 0.7906 [0.7452, 0.8366] | 0 [0, 0] | -0.00219 [-0.01307, +0.00816] |
