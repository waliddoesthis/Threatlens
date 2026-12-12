"""Training pairs for the retrieval fine-tuning: command line -> ATT&CK technique document.

python train/build_pairs.py <path to an atomic-red-team checkout>
  -> train/pairs.jsonl  (one row per Atomic test: query, gold technique id, positive text)

Source: the Atomic Red Team tests that are NOT in the alert benchmark. The benchmark keeps one
single-command Windows test per technique (eval/build_alert_questions.py); every other test of
the same checkout (commit a0e3f9bc) can be used for training, if three rules hold:

1. never the 107 benchmark tests themselves (matched by Atomic GUID);
2. no near-copy of a benchmark command: a training command whose token set overlaps a
   benchmark command's by Jaccard >= NEAR_DUP is dropped (same command, other arguments);
3. no label leak: commands that name a technique id or the Atomic folders are dropped, as in
   the benchmark.

Queries reuse the benchmark's alert wordings ("Process creation: ...", "EDR alert ...") because
that is the input format the app receives; the wording carries no label. Linux and macOS tests
(sh, bash) are kept too: they are other command lines for the same techniques. Multi-line tests
are kept when they have at most MAX_LINES commands, joined with " ; ".

The positive is the technique's first chunk as it is indexed (title + description), so the
encoder learns to put the command next to the document the benchmark expects.
"""

import json
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from build_alert_questions import _ARG, _LEAK, TEMPLATES  # noqa: E402

from threatlens.config import settings  # noqa: E402
from threatlens.index import tokenize  # noqa: E402

HERE = Path(__file__).parent
OUT = HERE / "pairs.jsonl"
BENCH = HERE.parent / "eval" / "questions_alerts.jsonl"
NEAR_DUP = 0.6
MAX_LINES = 4
MIN_LEN, MAX_LEN = 15, 400
EXECUTORS = {
    "command_prompt": "command_prompt",
    "powershell": "powershell",
    "sh": "command_prompt",  # same neutral wordings ("Process creation: ...")
    "bash": "command_prompt",
}
_CMD_IN_Q = re.compile(
    r"^(?:Process creation: |EDR alert on a workstation, command line: |"
    r"PowerShell script block log \(event 4104\): |Alert: powershell\.exe "
    r"executed: )?(.*?)(?: was run from cmd\.exe on a server\. What is this\?|"
    r" seen in PowerShell logs\. What technique is this and how do I detect "
    r"it\?)?$"
)


def jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def commands(test: dict) -> str | None:
    ex = test.get("executor") or {}
    if ex.get("name") not in EXECUTORS:
        return None
    defaults = {
        k: str(v.get("default", "")) for k, v in (test.get("input_arguments") or {}).items()
    }
    lines = [ln.strip() for ln in str(ex.get("command", "")).splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith(("#", "REM ", "::", "echo "))]
    if not 1 <= len(lines) <= MAX_LINES:
        return None
    cmd = " ; ".join(_ARG.sub(lambda m: defaults.get(m.group(1), ""), ln) for ln in lines)
    cmd = re.sub(r"\s+", " ", cmd).strip()
    if not MIN_LEN <= len(cmd) <= MAX_LEN or _LEAK.search(cmd):
        return None
    return cmd


def technique_texts() -> dict[str, str]:
    """attack:Txxxx -> text of its first indexed chunk."""
    out: dict[str, str] = {}
    with (settings.index_dir / "chunks.jsonl").open(encoding="utf-8") as f:
        for line in f:
            c = json.loads(line)
            if c["source"] == "attack" and c["doc_id"] not in out:
                out[c["doc_id"]] = c["text"]
    return out


def build(atomics: Path) -> list[dict]:
    bench = [json.loads(ln) for ln in BENCH.open(encoding="utf-8") if ln.strip()]
    bench_guids = {q["atomic_guid"] for q in bench}
    bench_tokens = [set(tokenize(_CMD_IN_Q.match(q["question"]).group(1))) for q in bench]
    texts = technique_texts()
    rows, dropped = [], {"benchmark": 0, "near_copy": 0, "no_doc": 0}
    for f in sorted(atomics.glob("T*/T*.yaml")):
        doc = yaml.safe_load(f.read_text(encoding="utf-8"))
        gold = f"attack:{doc['attack_technique']}"
        for test in doc.get("atomic_tests") or []:
            if test.get("auto_generated_guid") in bench_guids:
                dropped["benchmark"] += 1
                continue
            cmd = commands(test)
            if cmd is None:
                continue
            if gold not in texts:
                dropped["no_doc"] += 1
                continue
            toks = set(tokenize(cmd))
            if any(jaccard(toks, b) >= NEAR_DUP for b in bench_tokens):
                dropped["near_copy"] += 1
                continue
            templates = TEMPLATES[EXECUTORS[test["executor"]["name"]]]
            rows.append(
                {
                    "query": templates[len(rows) % len(templates)].format(cmd=cmd),
                    "gold_id": gold,
                    "positive": texts[gold],
                    "atomic_guid": test.get("auto_generated_guid", ""),
                }
            )
    print(f"{len(rows)} pairs, {len({r['gold_id'] for r in rows})} techniques; dropped {dropped}")
    return rows


def main() -> None:
    rows = build(Path(sys.argv[1]) / "atomics")
    with OUT.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"-> {OUT}")


if __name__ == "__main__":
    main()
