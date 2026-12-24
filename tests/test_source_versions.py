"""Exercise the ingestion CLI against small upstream responses, with no network or models."""

import io
import json
import zipfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from threatlens.config import settings
from threatlens.ingest import attack, certfr, kev, pins, processed_path, run, sigma

RSS = b"""<rss version="2.0"><channel>
<item><link>https://cert.cyber.gouv.fr/avis/older/</link>
<pubDate>Mon, 05 Jan 2026 10:00:00 +0000</pubDate></item>
<item><link>https://cert.cyber.gouv.fr/avis/newest/</link>
<pubDate>Tue, 06 Jan 2026 10:00:00 +0000</pubDate></item>
</channel></rss>"""


def cli(*args: str) -> None:
    run.main(list(args))


def response(url: str, status: int = 200, **kwargs) -> httpx.Response:
    return httpx.Response(status, request=httpx.Request("GET", url), **kwargs)


@pytest.fixture(autouse=True)
def live(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "live")
    monkeypatch.setattr(settings, "data_pin", "latest")
    monkeypatch.setattr(settings, "index_path", None)
    monkeypatch.setattr(settings, "github_token", "")
    monkeypatch.setattr(pins, "CERTFR_PINNED", ())
    for method in ("get", "head", "stream"):
        monkeypatch.setattr(httpx, method, lambda *a, **k: pytest.fail("unexpected HTTP call"))
    return settings.processed_dir / "manifest.json"


@pytest.fixture
def upstream(monkeypatch):
    """Keep probes and downloads separate so a cache hit cannot hide a missed refresh."""
    state = {"sha": "a" * 40, "etag": "v1", "catalog": "2026.01.01", "downloads": [], "ranges": []}

    def get(url, **kwargs):
        if url == certfr.URL:
            return response(url, content=RSS)
        assert url.startswith("https://api.github.com/repos/")
        return response(url, text=state["sha"])

    @contextmanager
    def stream(method, url, *, headers, **kwargs):
        assert method == "GET"
        if "Range" in headers:
            assert url == kev.URL and headers["Range"] == "bytes=0-4095"
            state["ranges"].append(url)

            # Server ignores Range. Only the first block may be consumed.
            def blocks():
                yield json.dumps({"catalogVersion": state["catalog"]}).encode().ljust(4096)
                pytest.fail("read beyond the catalog header")

            yield response(url, content=blocks())
            return
        if url == kev.URL:
            state["downloads"].append("kev")
            yield response(
                url,
                json={
                    "catalogVersion": state.get("actual", state["catalog"]),
                    "vulnerabilities": [{"cveID": "CVE-2026-1234"}],
                },
            )
        elif url == attack.source_url():
            state["downloads"].append("attack")
            yield response(
                url,
                json={
                    "objects": [
                        {
                            "type": "attack-pattern",
                            "name": state["sha"],
                            "external_references": [
                                {"source_name": "mitre-attack", "external_id": "T1001"}
                            ],
                        }
                    ]
                },
            )
        elif url.endswith("/master.zip"):
            state["downloads"].append("sigma")
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as archive:
                archive.writestr("sigma-master/rules/r.yml", "title: rule\nid: test\n")
            yield response(url, content=buf.getvalue())
        else:
            pytest.fail(f"unexpected download {url}")

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(
        httpx, "head", lambda url, **kw: response(url, headers={"ETag": state["etag"]})
    )
    monkeypatch.setattr(httpx, "stream", stream)
    return state


def test_live_repeated_then_changed(live, upstream, capsys):
    cli()
    before = live.read_bytes()
    manifest = json.loads(before)
    assert {name: m["ref"] for name, m in manifest.items()} == {
        "attack": "a" * 40,
        "sigma": "a" * 40,
        "kev": "2026.01.01",
        "certfr": "newest Tue, 06 Jan 2026 10:00:00 +0000",
    }
    assert upstream["downloads"] == ["attack", "kev", "sigma"]
    capsys.readouterr()
    cli()
    assert capsys.readouterr().out.count("[skip]") == 4
    assert live.read_bytes() == before
    assert upstream["downloads"] == ["attack", "kev", "sigma"]
    assert len(upstream["ranges"]) == 1

    upstream.update(sha="b" * 40, catalog="2026.01.02", etag="v2")
    cli()
    assert upstream["downloads"] == ["attack", "kev", "sigma"] * 2
    assert "b" * 40 in processed_path("attack").read_text()
    updated = json.loads(live.read_bytes())
    assert updated["kev"]["ref"] == "2026.01.02"
    assert updated["sigma"]["ref"] == "b" * 40
    assert updated["certfr"] == manifest["certfr"]


def test_reingesting_identical_sources_yields_empty_diffs(upstream):
    cli()
    folder = settings.data_dir / "changes"
    first = set(folder.glob("*.json"))
    assert len(first) == 1
    initial = json.loads(next(iter(first)).read_bytes())
    assert sum(len(delta["added"]) for delta in initial.values()) == 5
    cli()
    assert set(folder.glob("*.json")) == first  # all four skipped
    cli("--force")
    assert upstream["downloads"] == ["attack", "kev", "sigma"] * 2
    (second,) = set(folder.glob("*.json")) - first
    assert json.loads(second.read_bytes()) == {
        name: {"added": [], "changed": [], "removed": []} for name in run.INGESTERS
    }


def test_rotated_etag_is_not_a_catalog_version(live, upstream):
    cli("--only", "kev")
    original = json.loads(live.read_bytes())["kev"]
    upstream["etag"] = "cdn-rotation"
    cli("--only", "kev")
    cli("--only", "kev")
    assert len(upstream["ranges"]) == 2
    assert upstream["downloads"] == ["kev"]
    assert json.loads(live.read_bytes())["kev"] == {**original, "validator": "ETag: cdn-rotation"}


def test_kev_records_actual_catalog_not_probe(live, upstream):
    upstream["actual"] = "2025.12.31"
    result = run.refresh(["kev"])
    assert "kev" not in result.confirmed
    entry = json.loads(live.read_bytes())["kev"]
    assert entry["ref"] == "2025.12.31" and "validator" not in entry


def test_kev_no_validator_or_missing_catalog_version(live, upstream):
    upstream.update(etag="", catalog="")
    cli("--only", "kev")
    cli("--only", "kev")
    assert upstream["downloads"] == ["kev", "kev"]
    assert json.loads(live.read_bytes())["kev"]["ref"] == "unknown"


def test_kev_head_timeout_forces_ingest_and_clears_validator(live, upstream, monkeypatch):
    cli("--only", "kev")
    monkeypatch.setattr(httpx, "head", Mock(side_effect=httpx.TimeoutException("timeout")))
    upstream["catalog"] = "2026.01.03"
    result = run.refresh(["kev"])
    assert "kev" not in result.confirmed
    assert upstream["downloads"] == ["kev", "kev"]
    entry = json.loads(live.read_bytes())["kev"]
    assert entry["ref"] == "2026.01.03" and "validator" not in entry


def test_kev_last_modified_is_only_a_hint(live, upstream, monkeypatch):
    monkeypatch.setattr(
        httpx, "head", lambda url, **kw: response(url, headers={"Last-Modified": "yesterday"})
    )
    cli("--only", "kev")
    cli("--only", "kev")
    assert len(upstream["ranges"]) == 1
    assert json.loads(live.read_bytes())["kev"]["ref"] == "2026.01.01"


def test_certfr_revision_and_empty_feed(live, upstream, monkeypatch):
    cli("--only", "certfr")
    revised = RSS.replace(b"06 Jan", b"13 Jan")
    monkeypatch.setattr(httpx, "get", lambda url, **kw: response(url, content=revised))
    cli("--only", "certfr")
    before = live.read_bytes()
    assert "13 Jan" in json.loads(before)["certfr"]["ref"]
    monkeypatch.setattr(httpx, "get", lambda url, **kw: response(url, content=b"<rss/>"))
    ingest = Mock(wraps=certfr.ingest)
    monkeypatch.setattr(certfr, "ingest", ingest)
    cli("--only", "certfr")
    ingest.assert_called_once_with(force=True)
    assert live.read_bytes() == before


@pytest.mark.parametrize("token", ["", "optional-test-value"])
def test_github_master_sha(monkeypatch, token):
    monkeypatch.setattr(settings, "github_token", token)
    get = Mock(return_value=response("https://api.github.com", text="f" * 40 + "\n"))
    monkeypatch.setattr(httpx, "get", get)
    for module, repo in [(attack, "mitre/cti"), (sigma, "SigmaHQ/sigma")]:
        assert module.remote_version() == "f" * 40
        assert get.call_args.args == (f"https://api.github.com/repos/{repo}/commits/master",)
        headers = get.call_args.kwargs["headers"]
        assert headers["Accept"] == "application/vnd.github.sha"
        assert headers.get("Authorization") == (f"Bearer {token}" if token else None)


@pytest.mark.parametrize("failure", ["timeout", "rate_limit", "malformed"])
def test_unknown_version_forces_ingest_even_with_a_cache(live, upstream, monkeypatch, failure):
    cli("--only", "attack")
    if failure == "timeout":
        get = Mock(side_effect=httpx.TimeoutException("timeout"))
    else:
        get = Mock(
            return_value=response(
                "https://api.github.com", 429 if failure == "rate_limit" else 200, text="bad"
            )
        )
    monkeypatch.setattr(httpx, "get", get)
    cli("--only", "attack")
    assert upstream["downloads"] == ["attack", "attack"]
    assert json.loads(live.read_bytes())["attack"]["ref"] == "unknown"


def test_failed_ingest_preserves_manifest_and_continues(live, upstream, monkeypatch):
    cli("--only", "attack")
    folder = settings.data_dir / "changes"
    first = set(folder.glob("*.json"))
    original = json.loads(live.read_bytes())["attack"]
    upstream["sha"] = "b" * 40
    failed = Mock(side_effect=httpx.TimeoutException("timeout"))
    monkeypatch.setattr(attack, "ingest", failed)
    cli("--only", "attack", "sigma")
    failed.assert_called_once_with(force=True)
    manifest = json.loads(live.read_bytes())
    assert manifest["attack"] == original
    assert manifest["sigma"]["ref"] == "b" * 40
    (second,) = set(folder.glob("*.json")) - first
    assert set(json.loads(second.read_bytes())) == {"sigma"}


def test_check_reads_only_versions(live, upstream, capsys, monkeypatch):
    cli("--check")
    initial = capsys.readouterr().out.splitlines()
    assert all("stored=missing" in line and line.endswith("  changed") for line in initial[:-1])
    assert initial[-1] == "4 of 4 sources changed"
    assert not settings.data_dir.exists()
    assert not upstream["downloads"]
    cli()
    before = live.read_bytes()
    capsys.readouterr()
    upstream.update(sha="b" * 40, etag="v2", catalog="2026.01.02")
    monkeypatch.setattr(settings, "data_pin", "pinned")
    for module in run.INGESTERS.values():
        monkeypatch.setattr(module, "ingest", lambda **kwargs: pytest.fail("check ran ingest"))
    monkeypatch.setattr(sigma, "remote_version", Mock(side_effect=httpx.TimeoutException("down")))
    monkeypatch.setattr(Path, "write_text", lambda *a, **k: pytest.fail("check wrote a file"))
    cli("--check")
    out, err = capsys.readouterr()
    assert "version unavailable" in err
    assert f"stored={'a' * 40}  remote={'b' * 40}" in out
    assert "stored=2026.01.01  remote=2026.01.02" in out
    assert "remote=unknown" in out and "remote=newest" in out
    *rows, summary = out.splitlines()
    assert [row.split()[-1] for row in rows] == ["changed", "changed", "unknown", "unchanged"]
    assert summary == "2 of 4 sources changed"
    assert live.read_bytes() == before
    assert upstream["downloads"] == ["attack", "kev", "sigma"]


def test_check_summary_counts_selected_sources_once(upstream, capsys):
    cli()
    capsys.readouterr()
    upstream.update(sha="b" * 40, etag="v2", catalog="2026.01.02")
    cli("--check")
    assert capsys.readouterr().out.splitlines()[-1] == "3 of 4 sources changed"
    cli("--check", "--only", "attack", "certfr", "attack")
    assert capsys.readouterr().out.splitlines()[-1] == "1 of 2 sources changed"
    cli("--check", "--only", "certfr")
    assert capsys.readouterr().out.splitlines()[-1] == "0 of 1 source changed"


def test_force_and_missing_processed_output(upstream):
    cli("--only", "attack")
    cli("--only", "attack", "--force")
    processed_path("attack").unlink()
    cli("--only", "attack")
    assert upstream["downloads"] == ["attack"] * 3


def test_pinned_ingest_uses_existing_cache_without_probes(live, monkeypatch):
    settings.raw_dir.mkdir(parents=True)
    raw = settings.raw_dir / f"enterprise-attack-{pins.ATTACK_TAG}.json"
    raw.write_text('{"objects": []}')
    monkeypatch.setattr(settings, "data_pin", "pinned")
    cli("--only", "attack")
    assert json.loads(live.read_bytes())["attack"]["ref"] == pins.ATTACK_TAG
    assert not (settings.data_dir / "changes").exists()


@pytest.mark.parametrize("path", ["data", "data/index/child", "data/processed/child"])
def test_latest_rejects_pinned_paths_before_any_requests(monkeypatch, path):
    monkeypatch.setattr(settings, "data_dir", Path(run.__file__).resolve().parents[3] / path)
    with pytest.raises(SystemExit, match="DATA_DIR"):
        cli()


def test_latest_rejects_explicit_index_path(monkeypatch):
    monkeypatch.setattr(settings, "index_path", settings.data_dir / "index")
    with pytest.raises(SystemExit, match="INDEX_PATH"):
        cli()
