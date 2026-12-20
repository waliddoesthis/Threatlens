"""Offline document comparisons using the same JSONL format as the live ingesters."""

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from threatlens.config import settings
from threatlens.ingest import attack, certfr, diff, kev, run, sigma, write_processed
from threatlens.schema import Document, write_jsonl

EMPTY = {"added": [], "changed": [], "removed": []}


@pytest.fixture(autouse=True)
def live(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "live")
    monkeypatch.setattr(settings, "data_pin", "latest")
    monkeypatch.setattr(settings, "index_path", None)
    return settings.data_dir


def test_hash_uses_one_utf8_json_object():
    doc = Document("attack:T1", "attack", "ab", "c", "u", {"label": "sécurité"})
    fields = {"title": "ab", "text": "c", "url": "u", "metadata": {"label": "sécurité"}}
    encoded = json.dumps(fields, sort_keys=True, ensure_ascii=False).encode("utf-8")
    assert diff.document_hash(doc) == hashlib.sha256(encoded).hexdigest()
    assert diff.document_hash(doc) != diff.document_hash(replace(doc, title="a", text="bc"))
    assert diff.document_hash(doc) != diff.document_hash(replace(doc, url="other"))


def test_jsonl_changes_by_id_including_mitigations(live):
    old, new = live / "old.jsonl", live / "new.jsonl"
    first = Document("attack:T1", "attack", "title", "text", metadata={"mitigations": ["M1"]})
    second = replace(
        first, id="attack:T2", metadata={"platforms": ["B", "A"], "x": {"b": 1, "a": 2}}
    )
    write_jsonl(
        old, [first, second, replace(first, id="attack:T9"), replace(first, id="attack:T3")]
    )
    write_jsonl(
        new,
        [
            replace(first, id="attack:T8"),
            replace(second, metadata={"x": {"a": 2, "b": 1}, "platforms": ["A", "B"]}),
            replace(first, metadata={"mitigations": ["M2"]}),
            replace(first, id="attack:T4"),
        ],
    )
    before, after = diff.document_hashes(old), diff.document_hashes(new)
    assert diff.compare(before, after) == {
        "added": ["attack:T4", "attack:T8"],
        "changed": ["attack:T1"],
        "removed": ["attack:T3", "attack:T9"],
    }


def test_hash_preserves_order_for_other_lists():
    doc = Document("sigma:one", "sigma", "rule", "text", metadata={"steps": ["a", "b"]})
    reversed_steps = replace(doc, metadata={"steps": ["b", "a"]})
    assert diff.document_hash(doc) != diff.document_hash(reversed_steps)


def test_live_ingestion_same_second_and_removals(live, monkeypatch):
    clock = Mock()
    clock.now.return_value = datetime(2026, 12, 20, 15, 5, 6, tzinfo=UTC)
    monkeypatch.setattr(diff, "datetime", clock)
    monkeypatch.setattr(attack, "remote_version", lambda: "v1")
    first = Document("attack:T1", "attack", "title", "text")
    rows = [first, replace(first, id="attack:T2")]
    monkeypatch.setattr(attack, "ingest", lambda force: write_processed("attack", rows))
    run.main(["--only", "attack"])
    folder = live / "changes"
    original = folder / "2026-12-20T150506.json"
    assert json.loads(original.read_bytes())["attack"] == {
        **EMPTY,
        "added": ["attack:T1", "attack:T2"],
    }
    saved = original.read_bytes()
    rows[:] = [replace(first, text="new"), replace(first, id="attack:T3")]
    run.main(["--only", "attack", "--force"])
    assert original.read_bytes() == saved
    second = folder / "2026-12-20T150506_001.json"
    assert json.loads(second.read_bytes()) == {
        "attack": {"added": ["attack:T3"], "changed": ["attack:T1"], "removed": ["attack:T2"]}
    }
    assert set(folder.iterdir()) == {original, second}
    assert not settings.index_dir.exists()


def test_failed_write_preserves_previous_snapshot_and_has_no_report(live, monkeypatch):
    old = Document("attack:T1", "attack", "title", "text")
    write_processed("attack", [old])
    path = settings.processed_dir / "attack.jsonl"
    previous = path.read_bytes()
    bad = replace(old, id="attack:T2", metadata={"invalid": object()})
    monkeypatch.setattr(attack, "remote_version", lambda: "v2")
    monkeypatch.setattr(attack, "ingest", lambda force: write_processed("attack", [old, bad]))
    run.main(["--only", "attack"])
    assert path.read_bytes() == previous
    assert list(settings.processed_dir.iterdir()) == [path]
    assert not (live / "changes").exists()


def test_reordered_upstream_lists_do_not_change_rendered_text_or_metadata(live):
    def documents(reverse):
        def order(*args):
            return list(reversed(args)) if reverse else list(args)

        technique = {
            "type": "attack-pattern",
            "external_references": [{"source_name": "mitre-attack", "external_id": "T1"}],
            "x_mitre_platforms": order("Windows", "Linux"),
            "kill_chain_phases": order({"phase_name": "execution"}, {"phase_name": "discovery"}),
        }
        vuln = {"cveID": "CVE-2026-0010", "cwes": order("CWE-2", "CWE-1")}
        rule = {
            "title": "rule",
            "id": "test",
            "tags": order("attack.t1059", "attack.t1003"),
            "logsource": dict(order(("product", "windows"), ("category", "file"))),
            "detection": dict(order(("selection", {"field": "a"}), ("condition", "selection"))),
        }
        advisory = {
            "cves": order({"name": "CVE-2"}, {"name": "CVE-1"}),
            "revisions": order({"revision_date": "2026-01-02"}, {"revision_date": "2026-01-01"}),
            "risks": order({"description": "B"}, {"description": "A"}),
            "affected_systems": order({"description": "Y"}, {"description": "X"}),
        }
        return [
            *attack.parse({"objects": [technique]}),
            *kev.parse({"vulnerabilities": [vuln]}),
            sigma.rule_to_doc(rule, "rules/test.yml"),
            certfr.parse_advisory_json("CERTFR-2026-AVI-0001", advisory),
        ]

    old, new = live / "old.jsonl", live / "new.jsonl"
    write_jsonl(old, documents(False))
    write_jsonl(new, reversed(documents(True)))
    assert diff.compare(diff.document_hashes(old), diff.document_hashes(new)) == EMPTY
