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
from threatlens.schema import Chunk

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
def fixture_index(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "index_path", tmp_path / "index")
    monkeypatch.setattr(settings, "vector_store", "qdrant")
    monkeypatch.setattr(settings, "passage_prefix", "passage: ")
    chunks = [Chunk(cid, cid.split("#")[0], cid.split(":")[0], "Title", "Text") for cid in IDS]
    monkeypatch.setattr(build, "load_chunks", lambda: chunks)
    monkeypatch.setitem(sys.modules, "tqdm", SimpleNamespace(tqdm=lambda seq, **kw: seq))
    monkeypatch.setitem(
        sys.modules,
        "sentence_transformers",
        SimpleNamespace(SentenceTransformer=lambda name: FakeEncoder()),
    )
    memory = MemoryStore()
    monkeypatch.setattr(vectorstore, "get_store", lambda: memory)
    return memory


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
