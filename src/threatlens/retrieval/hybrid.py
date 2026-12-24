"""Hybrid retrieval: BM25 + dense, fused with Reciprocal Rank Fusion."""

from __future__ import annotations

import json
import pickle
import time
import weakref
from functools import lru_cache
from threading import Lock, Thread

import numpy as np
from filelock import FileLock

from threatlens.config import settings
from threatlens.graph import Graph
from threatlens.index import embedding_prefixes, tokenize
from threatlens.schema import Chunk, RetrievedChunk


class IndexUpdating(RuntimeError):
    """A request must retry instead of mixing two versions of the live index."""


def rrf(rankings: list[list[int]], k: int = 60) -> list[tuple[int, float]]:
    """Reciprocal Rank Fusion. rankings = lists of item ids, best first."""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank + 1)
    return sorted(scores.items(), key=lambda x: x[1], reverse=True)


def _watch_for_build(ref: weakref.ReferenceType[HybridRetriever]) -> None:
    """Release an idle live store even when the API receives no requests during an update."""
    while True:
        time.sleep(0.25)
        reader = ref()
        if reader is None or reader._store is None:
            return
        if reader.build_requested():
            reader.close_store()
            return
        del reader


class HybridRetriever:
    def __init__(self) -> None:
        idx = settings.index_dir
        self.index_dir = idx.resolve()
        self._dense_lock = Lock()
        self._store_lock = None
        if self.index_dir.match("data/live/index"):
            self._store_lock = FileLock(
                self.index_dir.parent / "store.lock", thread_local=False, timeout=5
            )
        meta_path = idx / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
        if meta.get("complete") is False:
            raise IndexUpdating("Incomplete index, rebuild with python -m threatlens.index.build")
        self.built_at = meta.get("built_at")
        self._sparse_only = meta.get("sparse_only", False)
        stores = meta.get("chunk_id_stores", [settings.vector_store])
        if meta.get("id_scheme") != "chunk_id" or settings.vector_store not in stores:
            raise RuntimeError(
                f"Dense index at {idx} lacks stable chunk ids for {settings.vector_store}. "
                "Please rebuild with python -m threatlens.index.build"
            )
        with (idx / "chunks.jsonl").open(encoding="utf-8") as f:
            self.chunks = [Chunk(**json.loads(line)) for line in f]
        self._positions = {c.chunk_id: i for i, c in enumerate(self.chunks)}
        with (idx / "bm25.pkl").open("rb") as f:
            self.bm25 = pickle.load(f)
        self._encoder = None
        self._store = None
        self.graph = Graph(self.chunks)

    def doc(self, doc_id: str) -> Chunk | None:
        """First chunk of a document by exact id, or None."""
        i = self.graph.first_chunk.get(doc_id)
        return self.chunks[i] if i is not None else None

    def build_requested(self) -> bool:
        """A version check alone leaves the store warm."""
        root = self.index_dir.parent
        if self._store_lock is None or not (root / "update.lock").exists():
            return False
        manifest = root / "manifest.json"
        return manifest.exists() and json.loads(manifest.read_text(encoding="utf-8")).get(
            "index_pending", False
        )

    def close_store(self) -> None:
        """Let an in-flight search finish before handing the store to the writer."""
        with self._dense_lock:
            if self._store is not None:
                self._store.close()
                self._store = None
                if self._store_lock is not None:
                    self._store_lock.release()

    def _load_dense(self) -> None:
        # loaded on first dense query, so BM25-only runs need no model download
        if self._sparse_only:
            raise RuntimeError("Sparse-only index, rebuild with python -m threatlens.index.build")
        if self._encoder is None:
            from sentence_transformers import SentenceTransformer

            self._encoder = SentenceTransformer(settings.embedding_model)
        if self._store is None:
            from threatlens.index.vectorstore import get_store

            if self._store_lock is None:
                self._store = get_store()
                return
            self._store_lock.acquire()
            try:
                meta = json.loads((self.index_dir / "meta.json").read_text(encoding="utf-8"))
                if meta.get("complete") is False or meta.get("built_at") != self.built_at:
                    raise IndexUpdating("Live index changed, retry the request")
                self._store = get_store()
            except BaseException:
                self._store_lock.release()
                raise
            Thread(target=_watch_for_build, args=(weakref.ref(self),), daemon=True).start()

    def bm25_search(self, query: str, k: int) -> list[int]:
        scores = self.bm25.get_scores(tokenize(query))
        top = np.argsort(scores)[::-1][:k]
        return [int(i) for i in top if scores[i] > 0]

    def dense_search(self, query: str, k: int) -> list[int]:
        with self._dense_lock:
            if self.build_requested():
                raise IndexUpdating("Live index update in progress, retry after the build")
            self._load_dense()
            qv = self._encoder.encode(
                embedding_prefixes(settings.embedding_model)[0] + query, normalize_embeddings=True
            )
            ids = self._store.search(qv, k)
        try:
            return [self._positions[cid] for cid in ids]
        except KeyError as exc:
            raise RuntimeError(
                f"dense index at {settings.index_dir} is out of sync with chunks.jsonl "
                f"(unknown chunk {exc.args[0]!r}), rebuild with python -m threatlens.index.build"
            ) from exc

    def search(
        self, query: str, k: int | None = None, mode: str = "hybrid", also: str | None = None
    ) -> list[RetrievedChunk]:
        """`also` is a second wording of the query (its translation); in hybrid mode both
        wordings are searched and all four rankings are fused."""
        k = k or settings.top_k_retrieve
        if mode == "bm25":
            ids = self.bm25_search(query, k)
            return [
                RetrievedChunk(self.chunks[i], 1.0 / (r + 1), "bm25") for r, i in enumerate(ids)
            ]
        if mode == "dense":
            ids = self.dense_search(query, k)
            return [
                RetrievedChunk(self.chunks[i], 1.0 / (r + 1), "dense") for r, i in enumerate(ids)
            ]
        rankings = [self.bm25_search(q, k) for q in (query, also) if q]
        rankings += [self.dense_search(q, k) for q in (query, also) if q]
        fused = rrf(rankings)[:k]
        return [RetrievedChunk(self.chunks[i], s, "hybrid") for i, s in fused]


@lru_cache(maxsize=1)
def get_retriever() -> HybridRetriever:
    return HybridRetriever()


def refresh_retriever() -> None:
    """Invalidate the cached chunks, BM25 and graph together at an API request boundary."""
    if not get_retriever.cache_info().currsize:
        return
    cached = get_retriever()
    idx = settings.index_dir.resolve()
    meta = json.loads((idx / "meta.json").read_text(encoding="utf-8"))
    if meta.get("complete") is False:
        raise IndexUpdating("Index build incomplete, retry after the update finishes")
    if idx != cached.index_dir or meta.get("built_at") != cached.built_at:
        cached.close_store()
        get_retriever.cache_clear()
        get_retriever()
