"""Score one retrieval configuration and keep the per-question scores, for paired comparisons.

EMBEDDING_MODEL=... INDEX_PATH=... python train/eval_run.py --label base --set alerts
  -> train/results/<label>-<set>.json

Same scoring as eval/run_retrieval_eval.py (it is imported); this script only keeps each
question's scores so that two runs (base encoder vs fine-tuned) can be compared question by
question in train/report.py.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from run_retrieval_eval import (  # noqa: E402
    load_questions,
    ranked_doc_ids,
    score,
    usable_questions,
)

from threatlens.config import settings  # noqa: E402
from threatlens.retrieval.hybrid import get_retriever  # noqa: E402

HERE = Path(__file__).parent
CE_CACHE = HERE / "results" / "cross_encoder_cache.pkl"  # not committed


def cache_reranker_on_disk() -> dict:
    """Cross-encoder scores memoised across runs: on a CPU they are most of the eval time,
    and the base and fine-tuned runs rescore many of the same (question, chunk) pairs."""
    import pickle

    from threatlens.retrieval import rerank as rr

    model = rr._model()
    memo = pickle.loads(CE_CACHE.read_bytes()) if CE_CACHE.exists() else {}

    class Cached:
        def predict(self, pairs):
            todo = [p for p in dict.fromkeys(pairs) if p not in memo]
            if todo:
                memo.update(zip(todo, (float(s) for s in model.predict(todo)), strict=True))
            return [memo[p] for p in pairs]

    rr._model = lambda: Cached()
    return memo


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--label", required=True)
    p.add_argument("--set", choices=["core", "alerts"], default="alerts", dest="qset")
    p.add_argument("--modes", nargs="*", default=["dense", "hybrid", "hybrid+rerank+rrf", "graph"])
    a = p.parse_args()
    retriever = get_retriever()
    memo = cache_reranker_on_disk()
    qs = usable_questions(load_questions(a.qset), {c.doc_id for c in retriever.chunks})
    out = {
        "label": a.label,
        "embedding_model": settings.embedding_model,
        "reranker_model": settings.reranker_model,
        "index_dir": str(settings.index_dir),
        "questions": [q["id"] for q in qs],
        "types": [q["type"] for q in qs],
        "gold": [q["gold_ids"] for q in qs],
        "scores": {},
    }
    for mode in a.modes:
        out["scores"][mode] = [
            score(ranked_doc_ids(retriever, q["question"], mode), set(q["gold_ids"])) for q in qs
        ]
        r5 = sum(s["recall@5"] for s in out["scores"][mode]) / len(qs)
        print(f"{a.label} {a.qset} {mode}: Recall@5 {r5:.3f}", flush=True)
        import pickle

        CE_CACHE.write_bytes(pickle.dumps(memo))
    path = HERE / "results" / f"{a.label}-{a.qset}.json"
    path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(f"-> {path}")


if __name__ == "__main__":
    main()
