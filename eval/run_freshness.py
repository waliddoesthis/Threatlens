"""Run or resume the frozen coverage comparison. Use --progress to read the checkpoint."""

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory

import httpx
from filelock import FileLock, Timeout

if __name__ == "__main__":
    # Apply before importing numpy and the model libraries. No downloads during a run.
    os.environ.update(
        OMP_NUM_THREADS="6",
        MKL_NUM_THREADS="6",
        OPENBLAS_NUM_THREADS="1",
        HF_HUB_OFFLINE="1",
        LITELLM_LOCAL_MODEL_COST_MAP="True",
        OLLAMA_API_BASE="http://127.0.0.1:11434",
        OLLAMA_HOST="127.0.0.1:11434",
        OLLAMA_NO_CLOUD="1",
    )

import run_retrieval_eval as ev  # noqa: E402
from metrics import paired_bootstrap  # noqa: E402

from threatlens.config import settings  # noqa: E402
from threatlens.retrieval import translate  # noqa: E402

DATA = ev.HERE.parent / "data"
OUT = ev.HERE / "results"
DB = OUT / ".freshness" / "scores.sqlite3"
SNAPSHOT = "live-eval-2026-12-24"
SEED = 42
MODES = {"fresh": ev.FRESH_MODES, "core": ev.MODES}
Key = tuple[str, str, str]  # run, question ID, mode
Scores = dict[Key, dict[str, float]]


def digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check_index(root: Path, expected: str) -> set[str]:
    """Derive coverage from what is actually indexed, including archived documents."""
    index = root / "index"
    meta = json.loads((index / "meta.json").read_bytes())
    chunks = index / "chunks.jsonl"
    if not meta["complete"] or meta["vector_store"] != "qdrant" or digest(chunks) != expected:
        raise SystemExit(f"Unexpected or incomplete index at {index}. Check the saved snapshot.")
    if meta["embedding_model"] != settings.embedding_model:
        raise SystemExit(f"Embedding model differs from {index}/meta.json")
    with chunks.open(encoding="utf-8") as f:
        return {json.loads(line)["doc_id"] for line in f}


def snapshot_info(questions: Path) -> dict:
    """Allow a clean checkout to use the snapshot recorded in the published report."""
    generated = OUT / "fresh-questions.json"
    if generated.is_file():
        info = json.loads(generated.read_bytes())
    else:
        info = json.loads((OUT / "freshness.json").read_bytes())["inputs"]["snapshot"]
    # Git may check out the generator's LF-terminated JSONL with Windows line endings.
    data = questions.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != info["questions_sha256"]:
        raise SystemExit("Fresh questions have changed since generation.")
    return info


def prepare() -> tuple[dict, dict, dict, dict]:
    """Verify the saved paired baseline before spending time on retrieval."""
    info = snapshot_info(ev.HERE / ev.SETS["fresh"])
    live = DATA / SNAPSHOT
    if info["snapshot"] != SNAPSHOT or digest(live / "manifest.json") != info["manifest_sha256"]:
        raise SystemExit("The frozen manifest differs from the question generator's snapshot.")
    pinned_ids = check_index(DATA, info["pinned_chunks_sha256"])
    live_ids = check_index(live, info["chunks_sha256"])
    questions = {name: ev.load_questions(name) for name in MODES}
    fresh, core = questions["fresh"], questions["core"]
    baseline = OUT / "retrieval-step1-comparison.json"
    saved = json.loads(baseline.read_bytes())
    reference = saved["scores"]["qdrant"]
    if (
        saved["chunks_sha256"] != info["pinned_chunks_sha256"]
        or saved["question_ids"] != [q["id"] for q in core]
        or len(core) != 117
        or len(fresh) != 227
    ):
        raise SystemExit("The question sets or pinned baseline do not match this comparison.")
    published = json.loads((OUT / "retrieval.json").read_bytes())["overall"]
    for row in published:
        scores = reference[row["mode"]]
        if len(scores) != len(core) or any(
            abs(mean(s[m] for s in scores) - row[m]) > 1e-12 for m in ev.METRICS
        ):
            raise SystemExit("Saved per-question scores disagree with the published baseline.")
    overlap = [q for q in fresh if pinned_ids.intersection(q["gold_ids"])]
    if len(overlap) != 15 or any(q["type"] != "description" for q in overlap):
        raise SystemExit("Expected 15 fresh descriptions with pinned gold.")
    if any(not live_ids.intersection(q["gold_ids"]) for q in fresh):
        raise SystemExit("A fresh question has no gold in the frozen index.")
    jobs = {"fresh-pinned": overlap, "fresh-live": fresh, "core-live": core}
    inputs = {
        "snapshot": info,
        "core_sha256": digest(ev.HERE / ev.SETS["core"]),
        "reference_sha256": digest(baseline),
        "modes": MODES,
        "keep_missing": True,
        "settings": {
            key: getattr(settings, key)
            for key in (
                "embedding_model",
                "reranker_model",
                "small_model",
                "vector_store",
                "top_k_retrieve",
                "graph_top_n",
                "use_reranker",
                "rerank_fusion",
                "query_prefix",
                "passage_prefix",
            )
        },
    }
    return questions, jobs, reference, inputs


def checkpoint(db: sqlite3.Connection, inputs: dict) -> Scores:
    """Refuse to mix incompatible runs. SQLite rolls back any interrupted score write."""
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS inputs (spec TEXT PRIMARY KEY)")
        db.execute("""CREATE TABLE IF NOT EXISTS scores (
            job TEXT, qid TEXT, mode TEXT, metrics TEXT, PRIMARY KEY(job, qid, mode))""")
        spec = json.dumps(inputs, sort_keys=True)
        row = db.execute("SELECT spec FROM inputs").fetchone()
        if row is None:
            db.execute("INSERT INTO inputs VALUES (?)", (spec,))
        elif row[0] != spec:
            raise SystemExit(f"Inputs changed. Restore the original inputs or archive {DB.parent}.")
    return {
        (job, qid, mode): json.loads(metrics)
        for job, qid, mode, metrics in db.execute("SELECT * FROM scores")
    }


def keys(jobs: dict) -> Iterator[Key]:
    for job, rows in jobs.items():
        for q in rows:
            for mode in MODES[job.split("-")[0]]:
                yield job, q["id"], mode


def progress(jobs: dict, scores: Scores) -> None:
    """Count actual retrieval work separately from reused and absent scores."""
    total = 0
    for job, rows in jobs.items():
        modes = MODES[job.split("-")[0]]
        done = sum(all((job, q["id"], m) in scores for m in modes) for q in rows)
        print(f"{job:14} {done:3}/{len(rows)} questions complete")
        total += len(rows) * len(modes)
    print(f"{len(scores)}/{total} mode scores saved ({len(scores) / total:.1%})")
    pending = next((k for k in keys(jobs) if k not in scores), None)
    if pending:
        print("Next unsaved:", *pending)


@contextmanager
def local_ollama() -> Iterator[None]:
    """Reuse the user's local server or start a private child for French translations."""
    process = None
    try:
        with httpx.Client(base_url="http://127.0.0.1:11434", trust_env=False, timeout=5) as client:
            for _ in range(30):
                try:
                    response = client.get("/api/tags")
                    response.raise_for_status()
                    break
                except httpx.ConnectError:
                    if process is None:
                        process = subprocess.Popen(
                            ["ollama", "serve"],
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                    time.sleep(1)
            else:
                raise SystemExit("Ollama is unavailable. Start it locally and rerun this command.")
            if not any(model["name"] == "llama3.1:8b" for model in response.json()["models"]):
                raise SystemExit("Ollama needs the local llama3.1:8b model. Scores are preserved.")
        yield
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            process.wait()


@contextmanager
def reader(root: Path) -> Iterator:
    """Qdrant may write locks and SQLite files on open. Use disposable copies for both sides."""
    with TemporaryDirectory(prefix="threatlens-eval-") as tmp:
        index = Path(tmp) / "index"
        shutil.copytree(root / "index", index, ignore=shutil.ignore_patterns("chroma", ".lock"))
        original = settings.data_dir, settings.index_path
        settings.data_dir, settings.index_path = root, index
        ev.get_retriever.cache_clear()
        try:
            retriever = ev.get_retriever()
            try:
                yield retriever
            finally:
                retriever.close_store()
        finally:
            settings.data_dir, settings.index_path = original
            ev.get_retriever.cache_clear()


def run_job(db: sqlite3.Connection, scores: Scores, retriever, job: str, rows: list[dict]) -> None:
    """Commit each mode immediately, including when a later mode of the same question fails."""
    modes = MODES[job.split("-")[0]]
    for n, q in enumerate(rows, 1):
        for mode in modes:
            key = job, q["id"], mode
            if key in scores:
                continue
            print(f"{job} {n}/{len(rows)} {q['id']} {mode}", flush=True)
            text = q["question"]
            if (
                mode == "graph+translate"
                and translate.is_french(text)
                and not translate.to_english(text)
            ):
                raise SystemExit("French translation failed. Check Ollama and rerun to resume.")
            ranked = ev.ranked_doc_ids(retriever, text, mode)
            metrics = ev.score(ranked, set(q["gold_ids"]))
            with db:
                db.execute("INSERT INTO scores VALUES (?,?,?,?)", (*key, json.dumps(metrics)))
            scores[key] = metrics


def update_times(folder: Path) -> dict:
    """Use completed log entries, preferring a 09:00 local run with real changes."""
    runs = []
    start = None
    for name in ("update.log.1", "update.log"):
        path = folder / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            stamp, _, message = line.partition("] ")
            if message == "Starting ThreatLens live update":
                start = datetime.fromisoformat(stamp[1:])
                counts = {}
            elif start is not None:
                match = re.match(r"(\w+)\s+[\d,]+ docs\s+\+(\d+) ~(\d+) -(\d+)", message)
                if match:
                    counts[match[1]] = list(map(int, match.groups()[1:]))
                if message.startswith("Finished ThreatLens live update"):
                    if message.endswith("(exit 0)") and len(counts) == 4:
                        seconds = (datetime.fromisoformat(stamp[1:]) - start).total_seconds()
                        runs.append(
                            {
                                "start": start.isoformat(),
                                "seconds": seconds,
                                "sources": counts,
                                "totals": list(map(sum, zip(*counts.values(), strict=True))),
                            }
                        )
                    start = None
    changed = [r for r in runs if any(r["totals"])]
    morning = [r for r in changed if datetime.fromisoformat(r["start"]).astimezone().hour == 9]
    return {"runs": runs, "changed": (morning or changed or [None])[-1]}


def paired_results(rows: list[dict], modes: list[str]) -> list[dict]:
    """Use the same question order on both sides, including zeros for absent documents."""
    results = []
    for mode in modes:
        for metric in ev.METRICS:
            pinned = [r["pinned"][mode][metric] for r in rows]
            live = [r["live"][mode][metric] for r in rows]
            delta, lo, hi = paired_bootstrap(live, pinned, seed=SEED)
            results.append(
                {
                    "mode": mode,
                    "metric": metric,
                    "n": len(rows),
                    "pinned": mean(pinned),
                    "live": mean(live),
                    "delta": delta,
                    "interval": [lo, hi],
                    "includes_zero": lo <= 0 <= hi,
                }
            )
    return results


def results(questions: dict, jobs: dict, reference: dict, scores: Scores) -> tuple[dict, dict]:
    """Keep the original gold denominator, including pinned-only IDs on the live side."""
    if set(scores) != set(keys(jobs)):
        raise ValueError("Incomplete or unexpected scores. Resume the evaluation first.")
    raw, groups = {}, {}
    overlap = {q["id"] for q in jobs["fresh-pinned"]}
    for name, modes in MODES.items():
        rows = []
        for i, q in enumerate(questions[name]):
            qid = q["id"]
            if name == "core":
                method = "saved Qdrant baseline"
                pinned = {m: reference[m][i] for m in modes}
            elif qid in overlap:
                method = "retrieved"
                pinned = {m: scores["fresh-pinned", qid, m] for m in modes}
            else:
                method = "absent gold"
                pinned = {m: ev.score([], set(q["gold_ids"])) for m in modes}
            live = {m: scores[f"{name}-live", qid, m] for m in modes}
            rows.append({**q, "pinned_method": method, "pinned": pinned, "live": live})
        raw[name] = rows
        if name == "core":
            groups["core"] = paired_results(rows, modes)
        else:
            for kind in ("exact_id", "description"):
                subset = [r for r in rows if r["type"] == kind]
                groups[kind] = paired_results(subset, modes)
                for source in ("kev", "certfr"):
                    part = [r for r in subset if r["source"] == source]
                    if part:
                        groups[f"{kind} / {source}"] = paired_results(part, modes)
    return raw, groups


def report(info: dict, groups: dict, timings: dict, n_overlap: int) -> str:
    """Separate the coverage experiment from the paired regression check."""
    selection = info["selection"]
    total = sum(v["counts"]["exact_id"] + v["counts"]["description"] for v in selection.values())
    lines = [
        "# Frozen corpus comparison",
        "",
        f"Snapshot `{info['snapshot']}`, checked {info['last_checked_at']}. "
        f"Question preview seed {info['seed']}. Scores use full gold sets on both indexes.",
        "",
        "## Coverage on template-generated questions",
        "",
        f"Only {n_overlap} of {total} questions had any pinned gold, all descriptions. "
        f"The remaining {total - n_overlap} received zero for every pinned metric without a search. "
        "The live run searched every question. Coverage includes changes in document availability. "
        "It cannot establish that the retrieval algorithm improved.",
        "",
        "Exact questions name the ID. Descriptions use product and weakness templates, "
        "with French wording for CERT-FR. Matching records from either corpus count as gold. "
        "The descriptive questions test retrieval without direct ID lookup.",
        "",
    ]
    for source, stats in selection.items():
        drops = stats["dropped_descriptions"]
        counts = ", ".join(f"{len(ids)} {reason}" for reason, ids in drops.items())
        lines.append(
            f"- {source} had {stats['live_only']} live-only documents. "
            f"Excluded {sum(map(len, drops.values()))} descriptions ({counts})."
        )
    lines += [
        "",
        "All intervals are paired 95% percentile bootstrap intervals for live minus pinned "
        f"over 2,000 question resamples with seed {SEED}. Full precision and other metrics "
        "are in [the JSON report](freshness.json).",
    ]
    for group, rows in groups.items():
        if group == "core":
            lines += [
                "",
                "## Original 117 questions",
                "",
                "The pinned scores come from [the saved Qdrant run](retrieval-step1-comparison.json). "
                "The chunk hash, question order and published means were verified. "
                "The live run used all seven modes. A difference is not shown when the interval "
                "includes zero. This does not establish equivalence.",
            ]
        else:
            lines += ["", f"### {group}"]
        lines += [
            "",
            "| Mode | n | Pinned R@5 | Live R@5 | Difference | 95% CI | Includes zero |",
            "|---|---:|---:|---:|---:|---|---|",
        ]
        for r in rows:
            if r["metric"] == "recall@5":
                lo, hi = r["interval"]
                lines.append(
                    f"| {r['mode']} | {r['n']} | {r['pinned']:.3f} | {r['live']:.3f} | "
                    f"{r['delta']:+.3f} | {lo:+.3f} to {hi:+.3f} | "
                    f"{'yes' if r['includes_zero'] else 'no'} |"
                )
    lines += [
        "",
        "## Update timing",
        "",
        "The [recorded full live rebuild after shutdown](../../docs/ROADMAP.md) "
        "took 642.72 s for 6,224 chunks. Its immediate unchanged repeat took 3.48 s.",
    ]
    if run := timings["changed"]:
        added, edited, removed = run["totals"]
        lines.append(
            f"The logged update at {run['start']} took {run['seconds']:g} s "
            f"for {added} added, {edited} edited and {removed} removed documents."
        )
    else:
        lines.append(
            "**Daily update with document changes — timing pending.** "
            "The live logs show no successful update with document changes."
        )
    lines += ["", "## Frozen source versions", ""]
    for name, source in info["sources"].items():
        lines.append(f"- {name} `{source['ref']}` ({source['documents']:,} documents)")
    return "\n".join(lines) + "\n"


def save_reports(
    questions: dict, jobs: dict, reference: dict, inputs: dict, scores: Scores
) -> None:
    """Regenerate reports from complete checkpoints without loading any models."""
    raw, groups = results(questions, jobs, reference, scores)
    timings = update_times(DATA / "live")
    details = {
        "inputs": inputs,
        "bootstrap": {"seed": SEED, "resamples": 2000},
        "update_times": timings,
        "comparisons": groups,
        "questions": raw,
    }
    md = report(inputs["snapshot"], groups, timings, len(jobs["fresh-pinned"]))
    for ext, body in (("json", json.dumps(details, indent=2, ensure_ascii=False)), ("md", md)):
        path = OUT / f"freshness.{ext}"
        temp = path.with_suffix(f".{ext}.tmp")
        temp.write_text(body, encoding="utf-8")
        temp.replace(path)
        print("Saved", path)


def run(db: sqlite3.Connection, jobs: dict, scores: Scores) -> None:
    """Reuse the cross-encoder cache across modes, while keeping retrievers isolated."""
    with local_ollama():
        ev.cache_reranker()
        for side, root in (("pinned", DATA), ("live", DATA / SNAPSHOT)):
            todo = {k: v for k, v in jobs.items() if k.endswith(side)}
            if any(k not in scores for k in keys(todo)):
                with reader(root) as retriever:
                    for job, rows in todo.items():
                        run_job(db, scores, retriever, job, rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--progress", action="store_true", help="Show saved counts without running")
    args = parser.parse_args()
    settings.vector_store = "qdrant"
    settings.small_model = "ollama_chat/llama3.1:8b"
    questions, jobs, reference, inputs = prepare()
    if args.progress:
        scores = {}
        if DB.exists():
            with closing(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)) as db:
                scores = {tuple(r): {} for r in db.execute("SELECT job, qid, mode FROM scores")}
        progress(jobs, scores)
        return
    DB.parent.mkdir(exist_ok=True)
    try:
        with FileLock(DB.with_suffix(".lock"), timeout=0), closing(sqlite3.connect(DB)) as db:
            scores = checkpoint(db, inputs)
            progress(jobs, scores)
            if any(k not in scores for k in keys(jobs)):
                run(db, jobs, scores)
            save_reports(questions, jobs, reference, inputs, scores)
    except Timeout:
        raise SystemExit("Another evaluation holds the checkpoint lock. Use --progress.") from None
    except KeyboardInterrupt:
        raise SystemExit("Interrupted. Rerun the same command to resume saved scores.") from None


if __name__ == "__main__":
    main()
