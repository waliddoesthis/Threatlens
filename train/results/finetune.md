# Fine-tuned encoder: results

Base: `BAAI/bge-small-en-v1.5`. Fine-tuned: same model, full fine-tuning on train/pairs.jsonl (787 Atomic Red Team command lines not in the benchmark, 186 techniques; 709 for training, 78 held out), MultipleNegativesRankingLoss (cached, 32 per batch), 3 epochs, lr 2e-5, CPU, 17.4 min. Reranker unchanged (`BAAI/bge-reranker-base`). Pinned corpus, 6,094 chunks. 95% CIs from 2,000 bootstrap resamples; Δ is paired.

Held-out training pairs (78), Recall@5 over the 186 technique texts: 0.372 → 0.628.

## 107 alerts

| Mode | N | Recall@5 before | Recall@5 after | Δ (95% CI) | MRR@10 before → after |
|---|---|---|---|---|---|
| dense | 107 | 0.056 (0.019–0.103) | 0.234 (0.159–0.318) | +0.178 (+0.112 to +0.252) | 0.028 → 0.167 |
| hybrid | 107 | 0.103 (0.047–0.168) | 0.243 (0.168–0.327) | +0.140 (+0.075 to +0.215) | 0.056 → 0.137 |
| hybrid+rerank+rrf | 107 | 0.150 (0.084–0.215) | 0.196 (0.131–0.280) | +0.047 (+0.000 to +0.093) | 0.067 → 0.121 |
| graph | 107 | 0.327 (0.243–0.411) | 0.449 (0.355–0.542) | +0.121 (+0.047 to +0.196) | 0.109 → 0.168 |

## 24 alerts whose technique has no training pair

| Mode | N | Recall@5 before | Recall@5 after | Δ (95% CI) | MRR@10 before → after |
|---|---|---|---|---|---|
| dense | 24 | 0.125 (0.000–0.250) | 0.208 (0.042–0.375) | +0.083 (+0.000 to +0.208) | 0.071 → 0.144 |
| hybrid | 24 | 0.208 (0.042–0.375) | 0.250 (0.083–0.417) | +0.042 (-0.083 to +0.167) | 0.114 → 0.184 |
| hybrid+rerank+rrf | 24 | 0.250 (0.083–0.458) | 0.208 (0.042–0.375) | -0.042 (-0.125 to +0.000) | 0.110 → 0.137 |
| graph | 24 | 0.250 (0.083–0.417) | 0.500 (0.292–0.708) | +0.250 (+0.083 to +0.417) | 0.127 → 0.203 |

## Technique-disjoint check

A second model (`noodd`) was trained without any pair of the techniques of the odd-numbered alerts (459 pairs, 12.1 min), then scored on those 54 alerts, which it has never seen a technique of.

| Mode | N | Recall@5 before | Recall@5 after | Δ (95% CI) | MRR@10 before → after |
|---|---|---|---|---|---|
| dense | 54 | 0.056 (0.000–0.130) | 0.204 (0.111–0.315) | +0.148 (+0.056 to +0.259) | 0.034 → 0.122 |
| hybrid | 54 | 0.111 (0.037–0.204) | 0.222 (0.111–0.333) | +0.111 (+0.019 to +0.222) | 0.053 → 0.136 |
| hybrid+rerank+rrf | 54 | 0.167 (0.074–0.278) | 0.185 (0.093–0.296) | +0.019 (-0.037 to +0.093) | 0.069 → 0.111 |
| graph | 54 | 0.352 (0.222–0.481) | 0.519 (0.389–0.648) | +0.167 (+0.056 to +0.296) | 0.109 → 0.193 |

## 117 core questions (no regression shown)

| Mode | N | Recall@5 before | Recall@5 after | Δ (95% CI) | MRR@10 before → after |
|---|---|---|---|---|---|
| hybrid | 117 | 0.887 (0.825–0.943) | 0.870 (0.805–0.927) | -0.017 (-0.060 to +0.017) | 0.727 → 0.683 |
| graph | 117 | 0.900 (0.843–0.952) | 0.883 (0.823–0.940) | -0.017 (-0.051 to +0.009) | 0.723 → 0.730 |

Changed questions (graph mode): q022 (CVE), q030 (detection), q036 (technique) lost; q094 (detection) gained.
