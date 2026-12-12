"""Compare two runs of train/eval_run.py question by question.

python train/report.py base-alerts ft-alerts [--subset FILE]
Prints Recall@5 / MRR@10 per mode for both runs, with 95% bootstrap CIs and the paired
difference. --subset keeps only the question ids listed in FILE (one per line).
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from metrics import bootstrap_ci, paired_bootstrap  # noqa: E402

HERE = Path(__file__).parent


def load(label: str) -> dict:
    return json.loads((HERE / "results" / f"{label}.json").read_text(encoding="utf-8"))


def compare(a: dict, b: dict, keep: set[str] | None = None) -> list[dict]:
    assert a["questions"] == b["questions"], "the two runs scored different questions"
    idx = [i for i, q in enumerate(a["questions"]) if keep is None or q in keep]
    rows = []
    for mode in a["scores"]:
        if mode not in b["scores"]:
            continue
        row = {"mode": mode, "n": len(idx)}
        for m in ("recall@5", "mrr@10"):
            x = [a["scores"][mode][i][m] for i in idx]
            y = [b["scores"][mode][i][m] for i in idx]
            d, lo, hi = paired_bootstrap(y, x)
            row[m] = {
                "before": round(sum(x) / len(x), 3),
                "before_ci": [round(v, 3) for v in bootstrap_ci(x)],
                "after": round(sum(y) / len(y), 3),
                "after_ci": [round(v, 3) for v in bootstrap_ci(y)],
                "delta": [round(d, 3), round(lo, 3), round(hi, 3)],
            }
        rows.append(row)
    return rows


def to_markdown(rows: list[dict]) -> str:
    md = [
        "| Mode | N | Recall@5 before | Recall@5 after | Δ (95% CI) | MRR@10 before → after |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        x, m = r["recall@5"], r["mrr@10"]
        md.append(
            f"| {r['mode']} | {r['n']} | {x['before']:.3f} ({x['before_ci'][0]:.3f}–"
            f"{x['before_ci'][1]:.3f}) | {x['after']:.3f} ({x['after_ci'][0]:.3f}–"
            f"{x['after_ci'][1]:.3f}) | {x['delta'][0]:+.3f} ({x['delta'][1]:+.3f} to "
            f"{x['delta'][2]:+.3f}) | {m['before']:.3f} → {m['after']:.3f} |"
        )
    return "\n".join(md)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("before")
    p.add_argument("after")
    p.add_argument("--subset", default="")
    a = p.parse_args()
    keep = {ln.strip() for ln in open(a.subset) if ln.strip()} if a.subset else None
    print(to_markdown(compare(load(a.before), load(a.after), keep)))


if __name__ == "__main__":
    main()
