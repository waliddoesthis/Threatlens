"""Exercise dense storage and retrieval offline, even in CI without either client."""

import hashlib
import json
import operator
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

import numpy as np
import pytest

from threatlens.config import settings
from threatlens.index import COLLECTION, build, vectorstore
from threatlens.index.vectorstore import ChromaStore, QdrantStore, VectorStore
from threatlens.retrieval.hybrid import HybridRetriever
from threatlens.schema import Chunk, Document, write_jsonl

IDS = ["attack:T1059.001#0", "kev:CVE-2024-3400#0", "attack:T1059.001#1"]
VECS = np.eye(3, dtype="float32")


def _matches(meta: dict, where: dict) -> bool:
    """Check the protocol's filter subset independently of the real clients."""
    if "$and" in where:
        return all(_matches(meta, part) for part in where["$and"])
    ((key, condition),) = where.items()
    if key not in meta:
        return False
    if not isinstance(condition, dict):
        return meta[key] == condition
    ((op, value),) = condition.items()
    compare = {
        "$contains": operator.contains,
        "$eq": operator.eq,
        "$gt": operator.gt,
        "$gte": operator.ge,
        "$lt": operator.lt,
        "$lte": operator.le,
    }
    return compare[op](meta[key], value)


class MemoryStore:
    """Use normalized fixture vectors so dot products give exact cosine rankings."""

    def __init__(self) -> None:
        self.rows: dict[str, tuple[np.ndarray, dict]] = {}

    def reset(self, dim: int) -> None:
        self.rows.clear()

    def upsert(self, ids: list[str], vectors: np.ndarray, metadatas: list[dict]) -> None:
        for cid, v, meta in zip(ids, vectors, metadatas, strict=True):
            self.rows[cid] = (v, meta)

    def delete(self, ids: list[str]) -> None:
        for cid in ids:
            self.rows.pop(cid, None)

    def ids(self) -> set[str]:
        return set(self.rows)

    def hashes(self) -> dict[str, str]:
        return {cid: meta["content_hash"] for cid, (_, meta) in self.rows.items()}

    def search(self, vector: np.ndarray, k: int, where: dict | None = None) -> list[str]:
        scores = {
            cid: float(v @ vector)
            for cid, (v, meta) in self.rows.items()
            if not where or _matches(meta, where)
        }
        return sorted(scores, key=scores.get, reverse=True)[:k]

    def close(self) -> None:
        pass


@pytest.fixture(params=["memory", "qdrant", "chroma"])
def store(request, tmp_path, monkeypatch):
    """Run the same contract with no dependencies and with each installed local client."""
    monkeypatch.setattr(vectorstore, "_PAGE_SIZE", 2)
    if request.param == "memory":
        instance = MemoryStore()
    else:
        pytest.importorskip("qdrant_client" if request.param == "qdrant" else "chromadb")
        instance = vectorstore.STORES[request.param](tmp_path / request.param)
    try:
        instance.reset(3)
        yield instance
    finally:
        instance.close()


def test_store_protocol(store: VectorStore):
    assert store.ids() == set()
    assert store.hashes() == {}
    store.upsert(
        IDS,
        VECS,
        [
            {"source": "attack", "platforms": ["Windows", "Linux"], "content_hash": "a"},
            {"source": "kev", "kev_date_added": 20240412, "cvss": 9.8, "content_hash": "b"},
            {"source": "attack", "platforms": ["Linux"], "content_hash": "c"},
        ],
    )
    assert store.ids() == set(IDS)
    assert store.hashes() == dict(zip(IDS, "abc", strict=True))
    assert store.search(VECS[2], 1) == [IDS[2]]
    where = {"$and": [{"source": "attack"}, {"platforms": {"$contains": "Windows"}}]}
    assert store.search(VECS[2], 1, where) == [IDS[0]]
    assert store.search(VECS[0], 2, {"kev_date_added": {"$gte": 20240412}}) == [IDS[1]]
    assert store.search(VECS[0], 1, {"cvss": {"$gt": 9.9}}) == []

    store.upsert(IDS[:1], -VECS[:1], [{"source": "attack", "content_hash": "new"}])
    assert store.hashes()[IDS[0]] == "new"
    assert store.search(VECS[0], 1, where) == []
    assert store.search(-VECS[0], 1) == [IDS[0]]
    store.delete(IDS[1:])
    assert store.ids() == {IDS[0]}
    assert store.hashes() == {IDS[0]: "new"}
    store.reset(3)
    assert store.ids() == set()


def test_vector_stores_agree(store: VectorStore):
    rng = np.random.default_rng(0)
    vecs = rng.normal(size=(50, 8)).astype("float32")
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)
    ids = [f"attack:T{i}#0" for i in range(len(vecs))]
    store.reset(8)
    store.upsert(ids, vecs, [{"content_hash": str(i)} for i in range(len(ids))])
    expected = [ids[i] for i in np.argsort(-(vecs @ vecs[7]))[:3]]
    assert store.search(vecs[7], 3) == expected


def test_chroma_omits_invalid_values(tmp_path):
    pytest.importorskip("chromadb")
    store = ChromaStore(tmp_path / "chroma")
    try:
        store.reset(3)
        meta = {"content_hash": "a", "platforms": [], "tactics": ["execution"], "cvss": None}
        store.upsert(IDS[:1], VECS[:1], [meta])
        saved = store.client.get_collection(COLLECTION).get(include=["metadatas"])
        assert saved["metadatas"] == [{"content_hash": "a", "tactics": ["execution"]}]
    finally:
        store.close()


def test_qdrant_uuid_keeps_original_chunk_id(tmp_path):
    pytest.importorskip("qdrant_client")
    store = QdrantStore(tmp_path / "qdrant")
    try:
        store.reset(3)
        store.upsert(IDS[:1], VECS[:1], [{"content_hash": "a"}])
        point_id = str(uuid5(NAMESPACE_URL, IDS[0]))
        (point,) = store.client.retrieve(COLLECTION, ids=[point_id])
        assert point.payload["chunk_id"] == IDS[0]
    finally:
        store.close()


def test_metadata_hash_depends_on_encoder_input():
    chunk = Chunk(
        IDS[0],
        "attack:T1059.001",
        "attack",
        "PowerShell",
        "café",
        metadata={"platforms": ["Windows"], "tactics": ["execution"]},
    )
    meta = build.chunk_metadata(chunk, "model", "prefix ")
    assert meta == {
        "doc_id": chunk.doc_id,
        "source": "attack",
        "title": "PowerShell",
        "platforms": ["Windows"],
        "tactics": ["execution"],
        "content_hash": hashlib.sha256("modelprefix café".encode()).hexdigest()[:16],
    }
    assert build.chunk_metadata(chunk, "other", "prefix ")["content_hash"] != meta["content_hash"]
    assert build.chunk_metadata(chunk, "model", "")["content_hash"] != meta["content_hash"]


@pytest.mark.parametrize("cvss", [0.0, 9.8, "9.8 (CRITICAL) CVSS:3.1/..."])
def test_optional_metadata(cvss):
    chunk = Chunk(
        IDS[1],
        "kev:CVE-2024-3400",
        "kev",
        "PAN-OS",
        "example",
        metadata={
            "platforms": [],
            "tactics": None,
            "date_added": "2024-04-12",
            "cvss": cvss,
            "vendor": None,
        },
    )
    meta = build.chunk_metadata(chunk, "model", "")
    assert meta["kev_date_added"] == 20240412
    assert meta["cvss"] == (0.0 if cvss == 0 else 9.8)
    assert isinstance(meta["cvss"], float)
    assert "tactics" not in meta and "platforms" not in meta
    assert None not in meta.values() and [] not in meta.values()


@pytest.mark.parametrize(
    "meta",
    [None, {}, {"id_scheme": "position"}, {"id_scheme": "chunk_id", "chunk_id_stores": ["chroma"]}],
)
def test_legacy_index_fails_before_loading_chunks(tmp_path: Path, monkeypatch, meta):
    monkeypatch.setattr(settings, "index_path", tmp_path)
    monkeypatch.setattr(settings, "vector_store", "qdrant")
    if meta is not None:
        (tmp_path / "meta.json").write_text(json.dumps(meta))
    with pytest.raises(RuntimeError, match=r"rebuild with python -m threatlens\.index\.build"):
        HybridRetriever()


class FakeEncoder:
    """Avoid any model import or download during a fixture build."""

    def get_sentence_embedding_dimension(self) -> int:
        return 3

    def encode(self, texts, normalize_embeddings):
        if isinstance(texts, str):
            return VECS[0]
        return VECS[: len(texts)]


@pytest.fixture
def offline_encoder(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "index_path", tmp_path / "index")
    monkeypatch.setattr(settings, "vector_store", "qdrant")
    monkeypatch.setattr(settings, "passage_prefix", "passage: ")
    monkeypatch.setitem(sys.modules, "tqdm", SimpleNamespace(tqdm=lambda seq, **kw: seq))
    monkeypatch.setitem(
        sys.modules,
        "sentence_transformers",
        SimpleNamespace(SentenceTransformer=lambda name: FakeEncoder()),
    )


@pytest.fixture
def offline_build(offline_encoder, monkeypatch):
    memory = MemoryStore()
    monkeypatch.setattr(vectorstore, "get_store", lambda: memory)
    return memory


@pytest.fixture
def fixture_index(offline_build, monkeypatch):
    chunks = [Chunk(cid, cid.split("#")[0], cid.split(":")[0], "Title", "Text") for cid in IDS]
    monkeypatch.setattr(build, "load_chunks", lambda: chunks)
    return offline_build


def test_build_and_retrieve_by_id_after_reordering(fixture_index):
    build.build()
    idx = settings.index_dir
    assert json.loads((idx / "meta.json").read_text())["id_scheme"] == "chunk_id"
    assert fixture_index.ids() == set(IDS)
    expected = hashlib.sha256((settings.embedding_model + "passage: Text").encode()).hexdigest()
    assert fixture_index.hashes()[IDS[0]] == expected[:16]

    path = idx / "chunks.jsonl"
    path.write_text("\n".join(reversed(path.read_text().splitlines())) + "\n")
    retriever = HybridRetriever()
    assert retriever.dense_search("query", 1) == [2]
    assert retriever.search("query", 1, "dense")[0].chunk.chunk_id == IDS[0]


def test_dense_search_refuses_stale_index(fixture_index):
    build.build()
    fixture_index.reset(3)
    fixture_index.upsert(["missing#0"], VECS[:1], [{"content_hash": "a"}])
    with pytest.raises(RuntimeError, match="out of sync.*missing#0"):
        HybridRetriever().dense_search("query", 1)


def test_sparse_only_build_still_supports_bm25(fixture_index):
    build.build(sparse_only=True)
    retriever = HybridRetriever()
    assert retriever.bm25 is not None
    with pytest.raises(RuntimeError, match="Sparse-only"):
        retriever.dense_search("query", 1)


def test_each_backend_needs_its_own_migration(fixture_index, monkeypatch):
    build.build()
    monkeypatch.setattr(settings, "vector_store", "chroma")
    with pytest.raises(RuntimeError, match="rebuild with python"):
        HybridRetriever()
    build.build()
    assert HybridRetriever().dense_search("query", 1) == [0]
    monkeypatch.setattr(settings, "vector_store", "qdrant")
    assert HybridRetriever().dense_search("query", 1) == [0]


def _meta() -> dict:
    return json.loads((settings.index_dir / "meta.json").read_text(encoding="utf-8"))


def _write_docs(**texts: str) -> None:
    docs = [Document(f"attack:{key}", "attack", key, text) for key, text in texts.items()]
    write_jsonl(settings.processed_dir / "attack.jsonl", docs)


def test_incremental_matches_fresh_build(offline_build, monkeypatch, tmp_path):
    """The full rebuild is an independent reference for add, change, delete and reuse."""
    _write_docs(A="old text", B="remove this", C="unchanged")
    build.build()
    full = _meta()
    assert full["complete"] is True and full["incremental"] is False
    assert (full["n_added"], full["n_changed"], full["n_deleted"]) == (3, 0, 0)
    assert full["passage_prefix"] == "passage: "
    assert full["query_prefix"] == build.embedding_prefixes(settings.embedding_model)[0]
    unchanged = offline_build.rows["attack:C#0"]
    embedded = []

    def track(self, texts, normalize_embeddings):
        embedded.extend(texts)
        return VECS[: len(texts)]

    monkeypatch.setattr(FakeEncoder, "encode", track)
    _write_docs(C="unchanged", A="edited text", D="added text")
    build.build(incremental=True)
    updated = _meta()
    assert updated["complete"] is True and updated["incremental"] is True
    assert (updated["n_added"], updated["n_changed"], updated["n_deleted"]) == (1, 1, 1)
    assert updated["built_at"] >= full["built_at"]
    assert embedded == ["passage: edited text", "passage: added text"]
    assert offline_build.rows["attack:C#0"] is unchanged
    assert offline_build.ids() == {"attack:A#0", "attack:C#0", "attack:D#0"}
    index = settings.index_dir
    rebuilt = MemoryStore()
    monkeypatch.setattr(vectorstore, "get_store", lambda: rebuilt)
    monkeypatch.setattr(settings, "index_path", tmp_path / "fresh")
    build.build()
    assert offline_build.ids() == rebuilt.ids()
    assert offline_build.hashes() == rebuilt.hashes()
    for name in ("chunks.jsonl", "bm25.pkl"):
        assert (index / name).read_bytes() == (settings.index_dir / name).read_bytes()


@pytest.mark.parametrize("remove", [False, True])
def test_no_embeddings_for_unchanged_or_deletion_only(offline_build, monkeypatch, remove):
    _write_docs(A="keep", B="other")
    build.build()
    if remove:
        _write_docs(A="keep")
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    monkeypatch.setitem(sys.modules, "tqdm", None)
    monkeypatch.setattr(offline_build, "upsert", lambda *args: pytest.fail("unexpected upsert"))
    (settings.index_dir / "bm25.pkl").write_bytes(b"stale")
    build.build(incremental=True)
    meta = _meta()
    assert (meta["n_added"], meta["n_changed"], meta["n_deleted"]) == (0, 0, int(remove))
    assert meta["complete"] is True
    assert len(offline_build.ids()) == (1 if remove else 2)
    assert len(HybridRetriever().chunks) == len(offline_build.ids())


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("embedding_model", "other-model"),
        ("query_prefix", "new query "),
        ("passage_prefix", "new passage "),
        ("chunk_size_words", 111),
        ("chunk_overlap_words", 7),
        ("vector_store", "chroma"),
    ],
)
def test_incremental_mismatch_leaves_index_untouched(offline_build, monkeypatch, key, value):
    _write_docs(A="old")
    build.build()
    index = settings.index_dir
    original = {p: p.read_bytes() for p in index.iterdir() if p.is_file()}
    _write_docs(A="edited")
    monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(vectorstore, "get_store", lambda: pytest.fail("opened incompatible store"))
    with pytest.raises(SystemExit, match=f"{key}.*full rebuild"):
        build.build(incremental=True)
    assert {p: p.read_bytes() for p in index.iterdir() if p.is_file()} == original


@pytest.mark.parametrize("missing", ["query_prefix", "passage_prefix", "complete"])
def test_incremental_requires_compatibility_metadata(fixture_index, missing):
    build.build()
    meta = _meta()
    del meta[missing]
    path = settings.index_dir / "meta.json"
    path.write_text(json.dumps(meta))
    with pytest.raises(SystemExit, match="full rebuild"):
        build.build(incremental=True)
    assert _meta() == meta


@pytest.mark.parametrize("incremental", [False, True])
def test_crash_requires_full_recovery(offline_build, monkeypatch, incremental):
    _write_docs(A="before")
    build.build()
    _write_docs(A="after", B="new")
    original = offline_build.upsert

    def interrupt(ids, vectors, metadatas):
        assert _meta()["complete"] is False
        original(ids[:1], vectors[:1], metadatas[:1])
        raise OSError("interrupted during upsert")

    with monkeypatch.context() as m:
        m.setattr(offline_build, "upsert", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            build.build(incremental=incremental)
    assert _meta()["complete"] is False
    with pytest.raises(SystemExit, match="incomplete.*full rebuild"):
        build.build(incremental=True)
    with pytest.raises(RuntimeError, match="Incomplete index"):
        HybridRetriever()
    build.build()
    assert _meta()["complete"] is True
    assert offline_build.ids() == {"attack:A#0", "attack:B#0"}


def test_incomplete_if_sparse_write_fails(offline_build, monkeypatch):
    _write_docs(A="before")
    build.build()

    def fail(*args):
        assert _meta()["complete"] is False
        raise OSError("disk full")

    monkeypatch.setattr(build, "_write_sparse", fail)
    with pytest.raises(OSError, match="disk full"):
        build.build(incremental=True)
    assert _meta()["complete"] is False


def test_metadata_only_edit_updates_filter_payload(offline_build):
    doc = Document("attack:A", "attack", "A", "same text", metadata={"platforms": ["Windows"]})
    path = settings.processed_dir / "attack.jsonl"
    write_jsonl(path, [doc])
    build.build()
    previous = offline_build.hashes()
    doc.metadata.clear()
    write_jsonl(path, [doc])
    build.build(incremental=True)
    assert offline_build.hashes() == previous
    assert _meta()["n_changed"] == 1
    assert "platforms" not in offline_build.rows["attack:A#0"][1]


def test_incremental_requires_existing_dense_build(offline_build):
    _write_docs(A="example")
    with pytest.raises(SystemExit, match="full rebuild"):
        build.build(incremental=True)
    assert not settings.index_dir.exists()
    build.build(sparse_only=True)
    with pytest.raises(SystemExit, match="sparse-only"):
        build.build(incremental=True)


def test_incremental_reconciles_store_hashes_even_when_files_match(offline_build):
    """The store itself determines what is missing, stale or obsolete."""
    _write_docs(A="alpha", B="beta", C="gamma")
    build.build()
    expected = offline_build.hashes()
    offline_build.delete(["attack:B#0"])
    offline_build.upsert(
        ["attack:A#0", "attack:obsolete#0"],
        VECS[:2],
        [{"content_hash": "stale"}, {"content_hash": "removed"}],
    )
    build.build(incremental=True)
    assert offline_build.hashes() == expected
    assert (_meta()["n_added"], _meta()["n_changed"], _meta()["n_deleted"]) == (1, 1, 1)


@pytest.mark.parametrize("backend", ["qdrant", "chroma"])
def test_incremental_reopens_local_store(offline_encoder, monkeypatch, backend):
    pytest.importorskip("qdrant_client" if backend == "qdrant" else "chromadb")
    monkeypatch.setattr(settings, "vector_store", backend)
    _write_docs(A="old", B="removed", C="unchanged")
    build.build()
    _write_docs(A="edited", C="unchanged", D="added")
    build.build(incremental=True)
    meta = _meta()
    assert (meta["n_added"], meta["n_changed"], meta["n_deleted"]) == (1, 1, 1)
    store = vectorstore.get_store()
    try:
        assert store.hashes() == {
            c.chunk_id: build.chunk_metadata(c, settings.embedding_model, meta["passage_prefix"])[
                "content_hash"
            ]
            for c in build.load_chunks()
        }
    finally:
        store.close()
