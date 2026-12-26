"""Verify gold matching and coverage scoring offline, including partial overlap."""

import hashlib
import json
import sqlite3
import sys
from contextlib import closing, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "eval"))
import run_freshness as fresh  # noqa: E402
import run_retrieval_eval as runner  # noqa: E402
from build_fresh_questions import IDENTIFIER, build_questions  # noqa: E402


def _kev(product: str, cwe: int) -> dict:
    return {
        "metadata": {"vendor": "Test", "product": product},
        "title": "CVE-2026-1234 Product issue",
        "text": f"CWE: CWE-{cwe}\nA sentence that must never appear in a question.",
    }


def test_new_questions_include_pinned_and_other_matching_documents():
    pinned = {"kev:old": _kev("Portal", 23), "kev:other": _kev("Other", 22)}
    live = {
        "kev:b": _kev("Portal", 22),
        "kev:a": _kev("Portal", 24),
        "kev:old": pinned["kev:old"],
        "kev:vague": _kev("Multiple Products", 22),
        "kev:unknown": _kev("Portal", 0),
    }
    rows, dropped = build_questions("kev", pinned, live)
    assert build_questions("kev", pinned, dict(reversed(live.items()))) == (rows, dropped)
    assert [r["gold_ids"][0] for r in rows if r["type"] == "exact_id"] == sorted(
        live.keys() - pinned.keys()
    )
    (description,) = [r for r in rows if r["type"] == "description"]
    assert description["gold_ids"] == ["kev:a", "kev:b", "kev:old"]
    assert description["question"] == "Which KEV entries cover path traversal in Test Portal?"
    assert dropped == {
        "duplicate product and type": ["kev:b"],
        "no specific product": ["kev:vague"],
        "no clear vulnerability type": ["kev:unknown"],
    }


def test_exclude_ambiguous_description_without_truncating_gold():
    pinned = {f"kev:{i}": _kev("Portal", 89) for i in range(5)}
    rows, dropped = build_questions("kev", pinned, {"kev:new": _kev("Portal", 89)})
    assert [q["type"] for q in rows] == ["exact_id"]
    assert dropped == {"too broad (more than five matches)": ["kev:new"]}


def test_french_description_matches_secondary_impact_in_older_record():
    old = {"title": "Failles dans Xen", "text": "Élévation de privilèges et déni de service."}
    new = {"title": "Vulnérabilité dans Xen (12 décembre 2026)", "text": "Déni de service."}
    rows, _ = build_questions(
        "certfr", {"certfr:CERTFR-2025-AVI-1": old}, {"certfr:CERTFR-2026-AVI-2": new}
    )
    exact, description = rows
    assert "CERTFR-2026-AVI-2" in exact["question"]
    assert description["question"].startswith("Quels avis du CERT-FR")
    assert not IDENTIFIER.search(description["question"])
    assert description["gold_ids"] == ["certfr:CERTFR-2025-AVI-1", "certfr:CERTFR-2026-AVI-2"]


def test_keep_missing_scores_full_gold_and_protects_reference(tmp_path, monkeypatch):
    rows = [
        {"id": "a", "type": "description", "question": "first", "gold_ids": ["one", "two"]},
        {"id": "b", "type": "exact_id", "question": "second", "gold_ids": ["three"]},
    ]
    monkeypatch.setattr(runner, "HERE", tmp_path)
    monkeypatch.setattr(runner, "load_questions", lambda name: rows)
    reader = SimpleNamespace(chunks=[SimpleNamespace(doc_id="one")])
    monkeypatch.setattr(runner, "get_retriever", lambda: reader)
    rank = Mock(return_value=["one"])
    monkeypatch.setattr(runner, "ranked_doc_ids", rank)
    monkeypatch.setattr(runner.settings, "index_path", tmp_path / "index")
    monkeypatch.setattr(runner, "corpus_refs", lambda: {})
    monkeypatch.setattr(runner.settings, "vector_store", "qdrant")
    results = tmp_path / "results"
    results.mkdir()
    reference = results / "retrieval.md"
    reference.write_text("unchanged")
    for keep in (False, True):
        args = ["eval", "--set", "fresh", "--comparison", "pinned", "--modes", "bm25"]
        monkeypatch.setattr(sys, "argv", args + (["--keep-missing"] if keep else []))
        runner.main()
        result = json.loads((results / "retrieval-fresh-pinned.json").read_bytes())
        assert result["question_ids"] == (["a", "b"] if keep else ["a"])
        scores = [row["recall@5"] for row in result["per_question"]["bm25"]]
        assert scores == ([0.5, 0.0] if keep else [1.0])
    assert [call.args[1] for call in rank.call_args_list] == ["first", "first"]
    assert reference.read_text() == "unchanged"


def test_published_snapshot_verifies_questions_without_local_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(fresh, "OUT", tmp_path)
    questions = tmp_path / "questions_fresh.jsonl"
    questions.write_bytes(b"{}\r\n")
    info = {"questions_sha256": hashlib.sha256(b"{}\n").hexdigest()}
    (tmp_path / "freshness.json").write_text(json.dumps({"inputs": {"snapshot": info}}))
    assert fresh.snapshot_info(questions) == info
    questions.write_bytes(b'{"id": 1}\n')
    with pytest.raises(SystemExit, match="questions have changed"):
        fresh.snapshot_info(questions)
    updated = {"questions_sha256": hashlib.sha256(questions.read_bytes()).hexdigest()}
    (tmp_path / "fresh-questions.json").write_text(json.dumps(updated))
    assert fresh.snapshot_info(questions) == updated


def test_interrupt_resume_and_report_keep_absent_questions(tmp_path, monkeypatch, capsys):
    """A fake retriever fails mid-question, then the second process reuses the first score."""
    overlap = dict(
        id="partial", source="kev", type="description", question="product", gold_ids=["old", "new"]
    )
    missing = dict(id="absent", source="kev", type="exact_id", question="id", gold_ids=["new"])
    core = dict(id="original", type="test", question="core", gold_ids=["old"])
    questions = {"fresh": [overlap, missing], "core": [core]}
    jobs = {"fresh-pinned": [overlap], "fresh-live": questions["fresh"], "core-live": [core]}
    baseline = {mode: [runner.score(["old"], {"old"})] for mode in runner.MODES}
    info = {
        "snapshot": "fixture",
        "last_checked_at": "2026-12-24",
        "sources": {},
        "seed": 42,
        "selection": {
            "kev": {
                "live_only": 1,
                "counts": {"description": 1, "exact_id": 1},
                "dropped_descriptions": {},
            }
        },
    }
    monkeypatch.setattr(fresh, "DATA", tmp_path)
    monkeypatch.setattr(fresh, "OUT", tmp_path)
    monkeypatch.setattr(fresh, "DB", tmp_path / "work/scores.sqlite3")
    monkeypatch.setattr(fresh, "prepare", lambda: (questions, jobs, baseline, {"snapshot": info}))
    monkeypatch.setattr(fresh, "local_ollama", nullcontext)
    monkeypatch.setattr(fresh, "reader", nullcontext)
    monkeypatch.setattr(runner, "cache_reranker", Mock())
    monkeypatch.setattr(runner.settings, "vector_store", "qdrant")
    monkeypatch.setattr(runner.settings, "small_model", "ollama_chat/llama3.1:8b")
    monkeypatch.setattr(sys, "argv", ["run_freshness.py"])
    interrupted = Mock(side_effect=[["old"], KeyboardInterrupt()])
    monkeypatch.setattr(runner, "ranked_doc_ids", interrupted)
    with pytest.raises(SystemExit, match="resume"):
        fresh.main()
    assert not (tmp_path / "freshness.md").exists()
    monkeypatch.setattr(sys, "argv", ["run_freshness.py", "--progress"])
    fresh.main()
    assert "1/16 mode scores saved" in capsys.readouterr().out

    rank = Mock(
        side_effect=lambda root, text, mode: ["old"] if root == tmp_path else ["old", "new"]
    )
    monkeypatch.setattr(runner, "ranked_doc_ids", rank)
    monkeypatch.setattr(sys, "argv", ["run_freshness.py"])
    fresh.main()
    assert rank.call_count == 15
    assert rank.call_args_list[0].args == (tmp_path, "product", runner.FRESH_MODES[1])
    assert all(c.args[1] == "product" for c in rank.call_args_list if c.args[0] == tmp_path)
    result = json.loads((tmp_path / "freshness.json").read_bytes())
    partial, absent = result["questions"]["fresh"]
    assert partial["pinned"]["bm25"]["recall@5"] == 0.5
    assert absent["pinned_method"] == "absent gold"
    assert all(not any(s.values()) for s in absent["pinned"].values())
    assert result["comparisons"]["description / kev"][0]["interval"] == [0.5, 0.5]
    assert result["comparisons"]["core"][0]["includes_zero"]
    report = (tmp_path / "freshness.md").read_text(encoding="utf-8")
    assert "received zero" in report
    assert "timing pending" in report
    assert not (tmp_path / "retrieval.md").exists()
    fresh.main()  # A finished checkpoint can regenerate the report with no model or retrieval.
    assert rank.call_count == 15 and runner.cache_reranker.call_count == 2
    with (
        closing(sqlite3.connect(fresh.DB)) as db,
        pytest.raises(SystemExit, match="Inputs changed"),
    ):
        fresh.checkpoint(db, {"snapshot": "different"})


def test_no_silent_translation_fallback_in_paired_run(monkeypatch):
    monkeypatch.setattr(fresh.translate, "to_english", lambda text: None)
    monkeypatch.setattr(runner, "ranked_doc_ids", Mock(return_value=[]))
    q = {"id": "test", "question": "Quels sont les risques ?", "gold_ids": ["one"]}
    with closing(sqlite3.connect(":memory:")) as db:
        scores = fresh.checkpoint(db, {})
        with pytest.raises(SystemExit, match="translation failed"):
            fresh.run_job(db, scores, None, "fresh-live", [q])
        assert len(fresh.checkpoint(db, {})) == 2


def test_daily_timing_requires_a_complete_successful_run(tmp_path):
    def log(changes, result):
        lines = ["[2026-12-26 08:00:00Z] Starting ThreatLens live update"]
        for source in ("attack", "sigma", "kev", "certfr"):
            delta = changes if source == "kev" else "+0 ~0 -0"
            lines.append(f"[2026-12-26 08:00:07Z] {source}  1,234 docs  {delta}  (v2)")
        lines.append(f"[2026-12-26 08:00:17Z] Finished ThreatLens live update (exit {result})")
        return "\n".join(lines) + "\n"

    path = tmp_path / "update.log"
    path.write_text(log("+3 ~4 -5", 1) + log("+0 ~0 -0", 0))
    assert fresh.update_times(tmp_path)["changed"] is None
    (tmp_path / "update.log.1").write_text(log("+2 ~3 -1", 0))
    measured = fresh.update_times(tmp_path)["changed"]
    assert measured["totals"] == [2, 3, 1]
    assert measured["seconds"] == 17
