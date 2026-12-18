"""Dense vector store behind one small interface: Qdrant (default) or Chroma.

Select with VECTOR_STORE=qdrant|chroma. Both run embedded, storing under data/index/<name>/.
Both expose the same chunk ids, independent of the order in chunks.jsonl.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from uuid import NAMESPACE_URL, uuid5

import numpy as np

from threatlens.config import settings
from threatlens.index import COLLECTION

if TYPE_CHECKING:
    from qdrant_client.models import Filter

_PAGE_SIZE = 256


class VectorStore(Protocol):
    """Keep dense keys independent of BM25 positions and backend-specific point ids.

    A where clause matches one field (equality, $contains or a numeric comparison)
    or combines clauses with $and. Both backends use Chroma's spelling.
    """

    def reset(self, dim: int) -> None: ...
    def upsert(self, ids: list[str], vectors: np.ndarray, metadatas: list[dict]) -> None: ...
    def delete(self, ids: list[str]) -> None: ...
    def ids(self) -> set[str]: ...
    def hashes(self) -> dict[str, str]: ...
    def search(self, vector: np.ndarray, k: int, where: dict | None = None) -> list[str]: ...
    def close(self) -> None: ...


def _point_id(chunk_id: str) -> str:
    """Qdrant accepts UUIDs, so derive the same point id for inserts and deletes."""
    return str(uuid5(NAMESPACE_URL, chunk_id))


def _qdrant_filter(where: dict) -> Filter:
    """Translate the shared filters without importing the optional client in CI."""
    from qdrant_client import models

    if "$and" in where:
        return models.Filter(must=[_qdrant_filter(part) for part in where["$and"]])

    ((key, value),) = where.items()
    op = "$eq"
    if isinstance(value, dict):
        ((op, value),) = value.items()
    if op == "$contains":
        condition = models.FieldCondition(key=key, match=models.MatchAny(any=[value]))
    elif op == "$eq":
        if isinstance(value, float):
            condition = models.FieldCondition(key=key, range=models.Range(gte=value, lte=value))
        else:
            condition = models.FieldCondition(key=key, match=models.MatchValue(value=value))
    elif op in {"$gt", "$gte", "$lt", "$lte"}:
        condition = models.FieldCondition(key=key, range=models.Range(**{op[1:]: value}))
    else:
        raise ValueError(f"Unsupported filter operator {op}")
    return models.Filter(must=[condition])


class QdrantStore:
    def __init__(self, path: Path) -> None:
        from qdrant_client import QdrantClient

        self.client = QdrantClient(path=str(path))

    def reset(self, dim: int) -> None:
        from qdrant_client import models

        if self.client.collection_exists(COLLECTION):
            # On Windows the local SQLite file can survive collection deletion while open.
            self.client.delete(COLLECTION, points_selector=models.Filter(must=[]))
            self.client.delete_collection(COLLECTION)
        self.client.create_collection(
            COLLECTION,
            vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE),
        )

    def upsert(self, ids: list[str], vectors: np.ndarray, metadatas: list[dict]) -> None:
        from qdrant_client import models

        points = [
            models.PointStruct(
                id=_point_id(cid), vector=v.tolist(), payload={**meta, "chunk_id": cid}
            )
            for cid, v, meta in zip(ids, vectors, metadatas, strict=True)
        ]
        if points:
            self.client.upsert(COLLECTION, points=points)

    def delete(self, ids: list[str]) -> None:
        from qdrant_client import models

        if ids:
            selector = models.PointIdsList(points=[_point_id(cid) for cid in ids])
            self.client.delete(COLLECTION, points_selector=selector)

    def _records(self) -> Iterator[dict]:
        """Read only the fields needed to compare builds, leaving embeddings on disk."""
        offset = None
        while True:
            points, offset = self.client.scroll(
                COLLECTION,
                limit=_PAGE_SIZE,
                offset=offset,
                with_payload=["chunk_id", "content_hash"],
                with_vectors=False,
            )
            for point in points:
                yield point.payload
            if offset is None:
                break

    def ids(self) -> set[str]:
        return {p["chunk_id"] for p in self._records()}

    def hashes(self) -> dict[str, str]:
        return {p["chunk_id"]: p["content_hash"] for p in self._records()}

    def search(self, vector: np.ndarray, k: int, where: dict | None = None) -> list[str]:
        res = self.client.query_points(
            COLLECTION,
            query=vector.tolist(),
            limit=k,
            with_payload=["chunk_id"],
            query_filter=_qdrant_filter(where) if where else None,
        )
        return [p.payload["chunk_id"] for p in res.points]

    def close(self) -> None:
        self.client.close()


class ChromaStore:
    def __init__(self, path: Path) -> None:
        import chromadb

        self.client = chromadb.PersistentClient(path=str(path))
        self.col = None

    def _col(self):
        if self.col is None:
            self.col = self.client.get_collection(COLLECTION)
        return self.col

    def reset(self, dim: int) -> None:
        if COLLECTION in [c.name for c in self.client.list_collections()]:
            self.client.delete_collection(COLLECTION)
        # cosine to match Qdrant (Chroma defaults to L2). Qdrant's local mode searches exactly;
        # Chroma's HNSW is approximate and at ef_search=100 missed true neighbours (dense
        # R@5 0.886 vs 0.914), so search wider.
        self.col = self.client.create_collection(
            COLLECTION, configuration={"hnsw": {"space": "cosine", "ef_search": 200}}
        )

    def upsert(self, ids: list[str], vectors: np.ndarray, metadatas: list[dict]) -> None:
        if ids:
            clean = [
                {key: val for key, val in m.items() if val is not None and val != []}
                for m in metadatas
            ]
            # Chroma merges metadata on upsert. Replace records that lost a field so that
            # e.g. a removed platform cannot keep matching a filter.
            incoming = dict(zip(ids, clean, strict=True))
            old = self._col().get(ids=ids, include=["metadatas"])
            self.delete(
                [
                    cid
                    for cid, meta in zip(old["ids"], old["metadatas"], strict=True)
                    if meta and meta.keys() - incoming[cid].keys()
                ]
            )
            self._col().upsert(ids=ids, embeddings=vectors.tolist(), metadatas=clean)

    def delete(self, ids: list[str]) -> None:
        if ids:
            self._col().delete(ids=ids)

    def _records(self) -> Iterator[tuple[str, dict]]:
        """Page through metadata without loading embeddings into memory."""
        offset = 0
        while True:
            page = self._col().get(limit=_PAGE_SIZE, offset=offset, include=["metadatas"])
            yield from zip(page["ids"], page["metadatas"], strict=True)
            if len(page["ids"]) < _PAGE_SIZE:
                break
            offset += _PAGE_SIZE

    def ids(self) -> set[str]:
        return {cid for cid, _ in self._records()}

    def hashes(self) -> dict[str, str]:
        return {cid: meta["content_hash"] for cid, meta in self._records()}

    def search(self, vector: np.ndarray, k: int, where: dict | None = None) -> list[str]:
        res = self._col().query(
            query_embeddings=[vector.tolist()], n_results=k, where=where or None, include=[]
        )
        return res["ids"][0]

    def close(self) -> None:
        pass  # PersistentClient writes through; nothing to flush


STORES = {"qdrant": QdrantStore, "chroma": ChromaStore}


def get_store(name: str | None = None) -> VectorStore:
    name = name or settings.vector_store
    if name not in STORES:
        raise ValueError(f"VECTOR_STORE must be one of {sorted(STORES)}, got {name!r}")
    return STORES[name](settings.index_dir / name)
