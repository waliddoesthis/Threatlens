"""Fine-tune the embedding model on command line -> technique pairs (train/pairs.jsonl).

python train/finetune_embedder.py [--exclude-techniques FILE] [--out models/bge-small-alerts]

Full fine-tuning of BAAI/bge-small-en-v1.5 (33M parameters: small enough for a CPU, so no
LoRA is needed) with (Cached)MultipleNegativesRankingLoss: in each batch, a command line must score its
own technique above the techniques of the other 31 command lines. NO_DUPLICATES batches keep
two commands of the same technique out of one batch, so a correct pair is never used as a
negative.

The settings are fixed in advance (below) and were not tuned on the alert benchmark: choosing
them on the 107 questions would make the benchmark a training set. 10% of the pairs are held
out to check that training converges, and the check is printed before and after.

--exclude-techniques drops every pair whose technique is listed (one doc id per line): used
to train a model that has never seen the techniques of half of the benchmark.
"""

import argparse
import json
import random
import time
from pathlib import Path

from datasets import Dataset
from sentence_transformers import (
    SentenceTransformer,
    SentenceTransformerTrainer,
    SentenceTransformerTrainingArguments,
)
from sentence_transformers.evaluation import InformationRetrievalEvaluator
from sentence_transformers.losses import CachedMultipleNegativesRankingLoss
from sentence_transformers.training_args import BatchSamplers

from threatlens.config import settings
from threatlens.index import embedding_prefixes

HERE = Path(__file__).parent
BASE = "BAAI/bge-small-en-v1.5"
EPOCHS, LR, BATCH, WARMUP, SEED, MAX_TOKENS = 3, 2e-5, 32, 0.1, 42, 256


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--pairs", default=str(HERE / "pairs.jsonl"))
    p.add_argument("--exclude-techniques", default="")
    p.add_argument("--out", default="models/bge-small-alerts")
    a = p.parse_args()

    rows = [json.loads(ln) for ln in open(a.pairs, encoding="utf-8") if ln.strip()]
    if a.exclude_techniques:
        excl = {ln.strip() for ln in open(a.exclude_techniques) if ln.strip()}
        rows = [r for r in rows if r["gold_id"] not in excl]
    random.Random(SEED).shuffle(rows)
    n_val = max(1, len(rows) // 10)
    val, train = rows[:n_val], rows[n_val:]
    print(
        f"{len(train)} training pairs, {len(val)} held out, "
        f"{len({r['gold_id'] for r in train})} techniques"
    )

    q_prefix, p_prefix = embedding_prefixes(BASE)
    train_ds = Dataset.from_dict(
        {
            "anchor": [q_prefix + r["query"] for r in train],
            "positive": [p_prefix + r["positive"] for r in train],
        }
    )
    # held-out check: rank all ATT&CK technique texts of the training set for each held-out query
    corpus = {r["gold_id"]: p_prefix + r["positive"] for r in rows}
    evaluator = InformationRetrievalEvaluator(
        queries={str(i): q_prefix + r["query"] for i, r in enumerate(val)},
        corpus=corpus,
        relevant_docs={str(i): {r["gold_id"]} for i, r in enumerate(val)},
        accuracy_at_k=[5],
        precision_recall_at_k=[5],
        mrr_at_k=[10],
        ndcg_at_k=[10],
        map_at_k=[10],
        name="heldout",
        show_progress_bar=False,
    )

    model = SentenceTransformer(BASE, device="cpu")
    model.max_seq_length = MAX_TOKENS  # chunks are 220 words; caps CPU memory
    before = evaluator(model)
    args = SentenceTransformerTrainingArguments(
        output_dir=str(HERE / "runs"),
        num_train_epochs=EPOCHS,
        per_device_train_batch_size=BATCH,
        learning_rate=LR,
        warmup_steps=WARMUP,  # a float is a ratio of the training steps
        batch_sampler=BatchSamplers.NO_DUPLICATES,
        save_strategy="no",
        dataloader_pin_memory=False,
        logging_steps=10,
        seed=SEED,
        report_to=[],
    )
    t0 = time.time()
    SentenceTransformerTrainer(
        model=model,
        args=args,
        train_dataset=train_ds,
        # cached variant: same loss over 32 pairs, computed 8 at a time to fit a laptop's RAM
        loss=CachedMultipleNegativesRankingLoss(model, mini_batch_size=8),
    ).train()
    minutes = (time.time() - t0) / 60
    after = evaluator(model)
    model.save(a.out)
    key = "heldout_cosine_recall@5"
    report = {
        "base": BASE,
        "epochs": EPOCHS,
        "lr": LR,
        "batch": BATCH,
        "warmup_ratio": WARMUP,
        "train_pairs": len(train),
        "heldout_pairs": len(val),
        "train_minutes": round(minutes, 1),
        "heldout_recall@5_before": round(before[key], 3),
        "heldout_recall@5_after": round(after[key], 3),
        "excluded_techniques_file": a.exclude_techniques,
        "device": "cpu",
        "index_dir": str(settings.index_dir),
    }
    (Path(a.out) / "training_report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
