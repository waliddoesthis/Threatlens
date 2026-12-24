"""Fixture manifests exercise both read modes without an index, models or network."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from threatlens import agent, api, freshness, pipeline
from threatlens.config import settings
from threatlens.llm.client import LLMResult
from threatlens.llm.prompts import build_messages


@pytest.fixture
def live(tmp_path, monkeypatch):
    root = tmp_path / "data" / "live"
    root.mkdir(parents=True)
    monkeypatch.setattr(settings, "data_dir", root.parent)
    monkeypatch.setattr(settings, "data_pin", "pinned")
    monkeypatch.setattr(settings, "index_path", root / "index")
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(2026, 12, 24, 12, tzinfo=UTC)
    monkeypatch.setattr(freshness, "datetime", clock)
    return root / "manifest.json"


def _manifest(path, entries, **kwargs):
    path.write_text(json.dumps({"sources": entries, **kwargs}), encoding="utf-8")


def test_sources_read_only_legacy_dates_and_failed_attempt(live):
    checked = "2026-12-24T11:00:00+00:00"
    _manifest(
        live,
        {
            "kev": {
                "last_checked_at": checked,
                "status": "unchanged",
                "ref": "2026.12.23",
                "documents": 100,
                "ingested_at": "2026-12-22",
            },
            "sigma": {"status": "failed", "last_checked_at": checked},
        },
    )
    reports = live.parent / "changes"
    reports.mkdir()
    (reports / "2026-12-12T103011_001.json").write_text('{"kev":{"added":["kev:1"]}}')
    (reports / "2026-12-22T103011.json").write_text('{"kev":{"changed":[]}}')
    before = live.read_bytes()
    response = TestClient(api.app).get("/sources")
    assert response.status_code == 200
    data = response.json()
    assert data["mode"] == "live"
    rows = {r["source"]: r for r in data["sources"]}
    assert set(rows) == {"kev", "attack", "sigma", "certfr"}
    assert rows["kev"] == {
        "source": "kev",
        "version": "2026.12.23",
        "documents": 100,
        "ingested_at": "2026-12-22",
        "last_attempt_at": checked,
        "last_checked_at": checked,
        "last_changed_at": "2026-12-12T10:30:11+00:00",
        "age_days": 0,
        "stale": False,
        "status": "unchanged",
    }
    assert rows["sigma"]["last_attempt_at"] == checked
    assert rows["sigma"]["last_checked_at"] is None
    assert rows["sigma"]["age_days"] is None
    assert freshness.corpus_line() == "Corpus as of: KEV 2026-12-24."
    assert live.read_bytes() == before


def test_missing_or_unreadable_metadata_never_supplies_a_date(live):
    for data in (None, "{", '{"sources":{"kev":{"last_checked_at":"bad"}}}'):
        if data:
            live.write_text(data)
        assert not freshness.corpus_line()
        assert all(row["age_days"] is None for row in freshness.source_report()["sources"])
    _manifest(live, {"kev": {"last_checked_at": "2026-12-24"}}, index_pending=True)
    assert not freshness.corpus_line()


def test_pinned_override_and_exact_benchmark_prompt(live, monkeypatch):
    _manifest(live, {"kev": {"last_checked_at": "2026-12-24"}})
    pinned = live.parent.parent
    monkeypatch.setattr(settings, "data_dir", live.parent)
    monkeypatch.setattr(settings, "data_pin", "latest")
    monkeypatch.setattr(settings, "index_path", pinned / "index")
    (pinned / "processed").mkdir()
    (pinned / "processed/manifest.json").write_text(
        '{"kev":{"ref":"snapshot","ingested_at":"2000-01-01","documents":56}}'
    )
    report = TestClient(api.app).get("/sources").json()
    assert report["mode"] == "pinned"
    assert not any(row["stale"] for row in report["sources"])
    assert next(row for row in report["sources"] if row["source"] == "kev")["version"] == "snapshot"
    system, user = build_messages("hello", [])
    # Freeze the system message from c27e49e as well as the exact user delimiters.
    assert hashlib.sha256(system["content"].encode()).hexdigest() == (
        "3824e7bc10a52871617faa4176fec9eda92adf8fec984d25f0bb0b3d2952859e"
    )
    assert user == {"role": "user", "content": "SOURCES:\n\n\nQUESTION:\nhello"}


@pytest.mark.parametrize("mode", ["agent", "pipeline"])
def test_live_answer_prompt_uses_only_confirmed_dates(live, monkeypatch, mode):
    entries = {
        name: {
            "ref": "a" * 40,
            "last_checked_at": "2026-12-24T00:00:00+00:00",
            "last_changed_at": "2026-12-09",
            "ingested_at": "2026-12-17",
        }
        for name in freshness.LABELS
    }
    _manifest(live, entries)
    monkeypatch.setattr(pipeline, "retrieve", lambda question: [])
    complete = Mock(return_value=LLMResult("DONE", "fake", 0, 0))
    monkeypatch.setattr(agent if mode == "agent" else pipeline, "complete", complete)
    pipeline.answer("example", mode=mode, force_model="fake")
    prompt = complete.call_args.args[1][-1]["content"]
    assert prompt == (
        "Corpus as of: KEV 2026-12-24, ATT&CK 2026-12-24, Sigma 2026-12-24, CERT-FR 2026-12-24."
        "\nSOURCES:\n\n\nQUESTION:\nexample"
    )


def test_sidebar_local_remote_and_disconnected(live, monkeypatch):
    app_test = pytest.importorskip("streamlit.testing.v1").AppTest
    monkeypatch.delenv("THREATLENS_API_URL", raising=False)
    path = Path(__file__).resolve().parents[1] / "app/streamlit_app.py"
    _manifest(
        live,
        {
            "kev": {
                "last_checked_at": "2026-12-16",
                "last_attempt_at": "2026-12-24",
                "last_changed_at": "2026-12-12",
                "status": "failed",
            }
        },
    )
    # Allow for cold imports of Streamlit's dataframe dependencies on Windows.
    app = app_test.from_file(str(path), default_timeout=30).run()
    assert not app.exception
    warnings = [item.value for item in app.sidebar.warning]
    assert any("KEV" in w and "failed" in w and "8 days" in w for w in warnings)
    assert any("freshness unknown" in w for w in warnings)
    row = app.sidebar.dataframe[0].value.set_index("Source").loc["KEV"]
    assert row["Checked"] == "2026-12-16" and row["Changed"] == "2026-12-12"

    monkeypatch.setenv("THREATLENS_API_URL", "https://example.test")
    with monkeypatch.context() as patch:
        patch.setattr(settings, "index_path", None)
        pinned = TestClient(api.app).get("/sources")
    get = Mock(return_value=pinned)
    monkeypatch.setattr(httpx, "get", get)
    app.run()
    assert get.call_args.args[0] == "https://example.test/sources"
    assert not app.exception and not app.sidebar.warning
    assert app.sidebar.caption[0].value == "Pinned corpus (frozen for the benchmark)"
    assert "ATT&CK-v20.1" in app.sidebar.dataframe[0].value["Version"].values
    get.side_effect = httpx.ConnectError("unavailable")
    app.run()
    assert not app.exception and app.text_area
    assert app.sidebar.caption[0].value == "Source details unavailable."
