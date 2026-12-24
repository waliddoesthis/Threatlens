"""Exercise the update command against a temporary live corpus, without network or models."""

import json
import os
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from filelock import FileLock

from threatlens import api, freshness, pipeline, update
from threatlens.config import settings
from threatlens.index import build, vectorstore
from threatlens.ingest import attack, run, sigma, write_processed
from threatlens.retrieval.hybrid import get_retriever
from threatlens.schema import Document


@pytest.fixture
def live(tmp_path, monkeypatch):
    root = tmp_path / "data"
    monkeypatch.setattr(update, "DATA", root)
    monkeypatch.setattr(settings, "data_dir", root / "live")
    monkeypatch.setattr(settings, "data_pin", "latest")
    monkeypatch.setattr(settings, "index_path", None)
    monkeypatch.setattr(settings, "vector_store", "qdrant")
    monkeypatch.setattr(run, "INGESTERS", {"attack": attack, "sigma": sigma})
    for module in (attack, sigma):
        monkeypatch.setattr(module, "remote_version", Mock(return_value="v1"))
        monkeypatch.setattr(module, "ingest", Mock(side_effect=pytest.fail))
    get_retriever.cache_clear()
    yield settings.data_dir
    get_retriever.cache_clear()


@pytest.fixture
def corpus(live, monkeypatch):
    docs = {
        "attack": [Document("attack:T1001", "attack", "test", "example")],
        "sigma": [
            Document("sigma:one", "sigma", "rule", "selection", metadata={"techniques": ["T1001"]})
        ],
    }
    for name, module in run.INGESTERS.items():

        def ingest(force, name=name):
            assert force
            return write_processed(name, docs[name])

        monkeypatch.setattr(module, "ingest", Mock(side_effect=ingest))
    # Keep the real builder, sparse artifacts, metadata and graph. Only replace dense work.
    monkeypatch.setattr(build, "_update_dense", Mock(return_value={}))
    return docs


@pytest.mark.parametrize(
    "setting,value",
    [
        ("data_pin", "pinned"),
        ("data_dir", "other"),
        ("index_path", "live/index"),
        ("index_path", "index"),
        ("index_path", "index/nested"),
    ],
)
def test_invalid_config_refused_before_io(live, monkeypatch, setting, value):
    monkeypatch.setattr(settings, setting, value if setting == "data_pin" else update.DATA / value)
    with pytest.raises(SystemExit, match=setting.upper()):
        update.main()
    attack.remote_version.assert_not_called()
    assert not update.DATA.exists()


@pytest.mark.parametrize("suffix", ["index", "index/child"])
def test_resolved_pinned_index_refused_without_override(live, monkeypatch, suffix):
    # Simulate the resolved target of a junction without requiring Windows link privileges.
    monkeypatch.setattr(type(settings), "index_dir", property(lambda self: update.DATA / suffix))
    with pytest.raises(SystemExit, match="DATA_DIR|pinned"):
        update.main()
    attack.remote_version.assert_not_called()
    assert not update.DATA.exists()


def test_first_build_then_only_check_timestamp(live, corpus, capsys):
    update.main()
    first = capsys.readouterr().out
    assert "Index: full build" in first
    assert first.count("+1 ~0 -0") == 2
    assert build._update_dense.call_args.args[-1] is False
    manifest = live / "manifest.json"
    state = json.loads(manifest.read_bytes())
    assert state["sources"]["attack"]["status"] == "changed"
    state["last_checked_at"] = "2001-01-01"
    manifest.write_text(json.dumps(state))
    files = {f: f.stat().st_mtime_ns for f in live.rglob("*") if f.is_file() and f != manifest}
    update.main()
    second = capsys.readouterr().out
    assert second.count("+0 ~0 -0") == 2 and "build skipped" in second
    assert build._update_dense.call_count == 1
    assert attack.ingest.call_count == sigma.ingest.call_count == 1
    assert attack.remote_version.call_count == sigma.remote_version.call_count == 2
    assert files == {
        f: f.stat().st_mtime_ns for f in live.rglob("*") if f.is_file() and f != manifest
    }
    after = json.loads(manifest.read_bytes())
    assert after["last_checked_at"] != state["last_checked_at"]
    assert after["sources"]["attack"]["last_checked_at"] == after["last_checked_at"]
    assert after["sources"]["attack"]["status"] == "unchanged"
    assert not (live / "update.lock").exists()


def test_new_version_without_doc_changes_skips_build(live, corpus):
    update.main()
    sigma.remote_version.return_value = "v2"
    update.main()
    assert sigma.ingest.call_count == 2
    assert build._update_dense.call_count == 1
    assert json.loads((live / "manifest.json").read_bytes())["sources"]["sigma"]["ref"] == "v2"


def test_only_document_changes_advance_last_changed(live, corpus, monkeypatch):
    clock = Mock(wraps=datetime)
    monkeypatch.setattr(update, "datetime", clock)
    path = live / "manifest.json"
    first = datetime(2026, 12, 1, tzinfo=UTC)
    for day in range(4):
        clock.now.return_value = first + timedelta(days=day)
        if day >= 2:
            sigma.remote_version.return_value = f"v{day}"
        if day == 3:
            corpus["sigma"][0].text = "changed"
        update.main()
        entry = json.loads(path.read_bytes())["sources"]["sigma"]
        now = clock.now.return_value.isoformat()
        assert entry["last_checked_at"] == entry["last_attempt_at"] == now
        assert entry["last_changed_at"] == (now if day == 3 else first.isoformat())


@pytest.mark.parametrize("failure", ["probe", "ingestion"])
def test_eight_failed_days_do_not_reset_age(live, corpus, monkeypatch, failure):
    clock = Mock(wraps=datetime)
    monkeypatch.setattr(update, "datetime", clock)
    monkeypatch.setattr(freshness, "datetime", clock)
    first = datetime(2026, 12, 1, tzinfo=UTC)
    clock.now.return_value = first
    update.main()
    if failure == "probe":
        attack.remote_version.side_effect = TimeoutError()
    else:
        attack.remote_version.return_value = "v2"
        attack.ingest.side_effect = RuntimeError("down")
    for day in range(1, 9):
        clock.now.return_value = first + timedelta(days=day)
        if failure == "probe":
            update.main()  # the fallback ingestion succeeds
        else:
            with pytest.raises(SystemExit, match="Failed sources: attack"):
                update.main()
        state = json.loads((live / "manifest.json").read_bytes())
        assert state["last_checked_at"] == first.isoformat()
        assert state["last_attempt_at"] == clock.now.return_value.isoformat()
        rows = {r["source"]: r for r in freshness.source_report()["sources"]}
        row = rows["attack"]
        assert row["status"] == "failed"
        assert row["last_attempt_at"] == state["last_attempt_at"]
        assert row["last_checked_at"] == row["last_changed_at"] == first.isoformat()
        assert row["age_days"] == day
        assert row["stale"] == (day > 7)
        assert rows["sigma"]["age_days"] == 0
        assert "ATT&CK 2026-12-01" in freshness.corpus_line()
    assert attack.ingest.call_count == 9


def test_incremental_refresh_reloads_api_graph(live, corpus, monkeypatch, capsys):
    update.main()
    first = get_retriever()
    assert first.graph.techniques_by_sigma["sigma:one"] == ["T1001"]
    monkeypatch.setattr(pipeline, "answer", Mock())
    request = api.AskRequest(question="example")
    api.ask(request)
    assert get_retriever() is first
    sigma.remote_version.return_value = "v2"
    corpus["sigma"][0].metadata["techniques"] = ["T1002"]
    attack.remote_version.return_value = "v2"
    corpus["attack"] = [Document("attack:T1002", "attack", "other", "example")]
    update.main()
    out = capsys.readouterr().out
    assert "+0 ~1 -0" in out and "+1 ~0 -1" in out
    assert build._update_dense.call_args.args[-1] is True
    api.ask(request)
    second = get_retriever()
    assert second is not first
    assert second.graph.techniques_by_sigma["sigma:one"] == ["T1002"]
    assert second.doc("attack:T1001") is None


def test_stream_reloads_after_recovery_with_no_new_documents(live, corpus, monkeypatch):
    update.main()
    first = get_retriever()
    http = TestClient(api.app)
    request = {"question": "example"}
    (settings.index_dir / "meta.json").write_text('{"complete":false}')
    assert http.post("/ask", json=request).status_code == 503
    update.main()
    assert build._update_dense.call_count == 2
    assert build._update_dense.call_args.args[-1] is False
    monkeypatch.setattr(pipeline, "answer_events", lambda *a, **kw: iter([{"type": "ready"}]))
    assert "ready" in http.post("/ask/stream", json=request).text
    assert get_retriever() is not first


def test_incomplete_index_forces_rebuild_and_releases_lock(live, corpus):
    build._update_dense.side_effect = RuntimeError("interrupted")
    with pytest.raises(RuntimeError, match="interrupted"):
        update.main()
    assert not (live / "update.lock").exists()
    assert json.loads((live / "index/meta.json").read_bytes())["complete"] is False
    build._update_dense.side_effect = None
    update.main()
    assert build._update_dense.call_args.args[-1] is False
    assert json.loads((live / "index/meta.json").read_bytes())["complete"] is True
    assert attack.ingest.call_count == 1


def test_lock_blocks_competitor_and_expires(live, corpus):
    path = live / "update.lock"
    with update._update_lock():
        with pytest.raises(SystemExit, match="Another update"):
            update.main()
        assert path.exists()
        attack.remote_version.assert_not_called()
    path.write_text("stale")
    old = time.time() - 7201
    os.utime(path, (old, old))
    update.main()
    assert not path.exists()
    assert build._update_dense.call_count == 1


def test_partial_failure_still_indexes_successful_source(live, corpus):
    attack.ingest.side_effect = RuntimeError("source down")
    with pytest.raises(SystemExit, match="Failed sources: attack"):
        update.main()
    state = json.loads((live / "manifest.json").read_bytes())
    assert state["sources"]["attack"]["status"] == "failed"
    assert state["sources"]["attack"]["last_checked_at"] is None
    assert state["last_checked_at"] is None
    assert "ATT&CK" not in freshness.corpus_line()
    assert state["sources"]["sigma"]["status"] == "changed"
    assert get_retriever().doc("sigma:one") is not None
    assert not (live / "update.lock").exists()


def test_warm_store_released_only_for_build(live, corpus, monkeypatch):
    update.main()
    reader = get_retriever()
    reader._encoder = Mock()
    store = Mock()
    store.search.return_value = ["attack:T1001#0"]
    factory = Mock(return_value=store)
    monkeypatch.setattr(vectorstore, "get_store", factory)
    try:
        reader.dense_search("example", 1)
        update.main()
        reader.dense_search("again", 1)
        factory.assert_called_once()
        store.close.assert_not_called()
        attack.remote_version.return_value = "v2"
        corpus["attack"][0].text = "edited"
        update.main()
        store.close.assert_called_once()
        assert build._update_dense.call_args.args[-1] is True
        # An unlocked POSIX store.lock can remain on disk between clients.
        with FileLock(live / "store.lock", timeout=0):
            assert reader._store is None
    finally:
        reader.close_store()


def test_busy_store_exits_cleanly_and_retries_pending_changes(live, corpus, monkeypatch):
    update.main()
    attack.remote_version.return_value = "v2"
    corpus["attack"][0].text = "edited"
    # Hold a real reader lock but skip the 30-second wait in the test.
    monkeypatch.setattr(update, "FileLock", lambda path, timeout: FileLock(path, timeout=0))
    with FileLock(live / "store.lock", timeout=0) as reader:
        with pytest.raises(SystemExit, match=r"store\.lock.*retry.*API or Streamlit") as exc:
            update.main()
        assert exc.value.__suppress_context__
        assert reader.is_locked
        assert not (live / "update.lock").exists()
        assert json.loads((live / "manifest.json").read_bytes())["index_pending"]
        assert build._update_dense.call_count == 1
    update.main()
    assert build._update_dense.call_count == 2
    assert build._update_dense.call_args.args[-1] is True
    assert not json.loads((live / "manifest.json").read_bytes())["index_pending"]


def test_failed_build_before_meta_write_retries_pending_diff(live, corpus, monkeypatch):
    update.main()
    attack.remote_version.return_value = "v2"
    corpus["attack"][0].text = "edit"
    with monkeypatch.context() as patch:
        patch.setattr(build, "build", Mock(side_effect=RuntimeError("busy")))
        with pytest.raises(RuntimeError, match="busy"):
            update.main()
    assert json.loads((live / "manifest.json").read_bytes())["index_pending"]
    update.main()
    assert build._update_dense.call_args.args[-1] is True
    assert not json.loads((live / "manifest.json").read_bytes())["index_pending"]
