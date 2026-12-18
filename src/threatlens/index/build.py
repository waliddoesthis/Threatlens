"""Build dense and BM25 indexes, optionally reusing unchanged vectors.

python -m threatlens.index.build [--sparse-only | --incremental]
Outputs in data/index/: chunks.jsonl, bm25.pkl, and qdrant/ or chroma/ (VECTOR_STORE)
"""

import argparse
import hashlib
import json
import pickle
import shutil
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from rank_bm25 import BM25Okapi

from threatlens.chunking import chunk_document
from threatlens.config import settings
from threatlens.index import corpus_refs, embedding_prefixes, tokenize
from threatlens.index.vectorstore import STORES, VectorStore
from threatlens.schema import Chunk, read_jsonl


def load_chunks() -> list[Chunk]:
    chunks: list[Chunk] = []
    files = sorted(settings.processed_dir.glob("*.jsonl"))
    if not files:
        raise SystemExit("No processed data. Run `make ingest` first.")
    for f in files:
        for doc in read_jsonl(f):
            chunks += chunk_document(doc, settings.chunk_size_words, settings.chunk_overlap_words)
    return chunks


def chunk_metadata(chunk: Chunk, model: str, passage_prefix: str) -> dict:
    """Hash exactly the model name and encoder input, independent of chunk position."""
    fingerprint = (model + passage_prefix + chunk.text).encode("utf-8")
    meta = {
        "doc_id": chunk.doc_id,
        "source": chunk.source,
        "title": chunk.title,
        "content_hash": hashlib.sha256(fingerprint).hexdigest()[:16],
    }
    for key in ("platforms", "tactics"):
        if values := chunk.metadata.get(key):
            meta[key] = values
    if chunk.source == "kev" and (added := chunk.metadata.get("date_added")):
        meta["kev_date_added"] = int(added.replace("-", ""))
    score = chunk.metadata.get("cvss")
    if score is not None and score != "":
        # NVD currently includes the severity and vector after the score.
        meta["cvss"] = float(str(score).split()[0])
    return meta


def _dense_config() -> dict:
    """Compare effective instructions, including defaults inferred from the model."""
    query, passage = embedding_prefixes(settings.embedding_model)
    return {
        "embedding_model": settings.embedding_model,
        "query_prefix": query,
        "passage_prefix": passage,
        "chunk_size_words": settings.chunk_size_words,
        "chunk_overlap_words": settings.chunk_overlap_words,
        "vector_store": settings.vector_store,
    }


def _previous_build(path: Path, config: dict, incremental: bool) -> dict:
    """Reject incompatible reuse before touching any index files or opening the client."""
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    if incremental:
        expected = {**config, "id_scheme": "chunk_id"}
        issues = [key for key, value in expected.items() if meta.get(key) != value]
        if meta.get("complete") is not True:
            issues.append("incomplete or missing build")
        if meta.get("sparse_only"):
            issues.append("sparse-only index")
        if issues:
            raise SystemExit(
                f"Cannot update index ({', '.join(issues)}). "
                "Run a full rebuild with python -m threatlens.index.build"
            )
    return meta


def _write_meta(path: Path, meta: dict) -> None:
    """Publish each state atomically so a crash cannot leave a partial JSON document."""
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    tmp.replace(path)


def _write_sparse(out: Path, chunks: list[Chunk]) -> str:
    """BM25 positions can shift even when a chunk's embedding stays valid."""
    path = out / "chunks.jsonl"
    with path.open("w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(asdict(c), ensure_ascii=False) + "\n")

    bm25 = BM25Okapi([tokenize(f"{c.title} {c.text}") for c in chunks])
    with (out / "bm25.pkl").open("wb") as f:
        pickle.dump(bm25, f)
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _metadata_changes(path: Path, metadata: dict[str, dict], prefix: str) -> set[str]:
    """Catch payload edits such as changed platforms even when the embedded text is identical."""
    changed = set()
    with path.open(encoding="utf-8") as f:
        for line in f:
            old = Chunk(**json.loads(line))
            if (
                old.chunk_id in metadata
                and chunk_metadata(old, settings.embedding_model, prefix) != metadata[old.chunk_id]
            ):
                changed.add(old.chunk_id)
    return changed


def _embed(
    store: VectorStore, pending: list[Chunk], metadata: dict[str, dict], prefix: str, *, reset: bool
) -> None:
    """Keep the encoder and progress dependency off the no-change and deletion-only paths."""
    from sentence_transformers import SentenceTransformer
    from tqdm import tqdm

    model = SentenceTransformer(settings.embedding_model)
    if reset:
        store.reset(model.get_sentence_embedding_dimension())
    batch = 256
    for i in tqdm(range(0, len(pending), batch), desc=f"embedding -> {settings.vector_store}"):
        part = pending[i : i + batch]
        ids = [c.chunk_id for c in part]
        vecs = model.encode([prefix + c.text for c in part], normalize_embeddings=True)
        store.upsert(ids, vecs, [metadata[cid] for cid in ids])


def _update_dense(out: Path, chunks: list[Chunk], prefix: str, incremental: bool) -> dict:
    """Use the selected store as the source of truth for existing vectors."""
    from threatlens.index.vectorstore import get_store

    metadata = {c.chunk_id: chunk_metadata(c, settings.embedding_model, prefix) for c in chunks}
    # A collection reset alone has left stale points on Windows. Only full builds start fresh.
    folder = out / settings.vector_store
    if not incremental and folder.exists():
        shutil.rmtree(folder)
    store = get_store()
    try:
        previous = store.hashes() if incremental else {}
        added = metadata.keys() - previous.keys()
        deleted = previous.keys() - metadata.keys()
        changed = {
            cid
            for cid in metadata.keys() & previous.keys()
            if metadata[cid]["content_hash"] != previous[cid]
        }
        if incremental:
            changed.update(_metadata_changes(out / "chunks.jsonl", metadata, prefix) - added)
        pending = [c for c in chunks if c.chunk_id in added or c.chunk_id in changed]
        if pending:
            _embed(store, pending, metadata, prefix, reset=not incremental)
        if deleted:
            store.delete(sorted(deleted))
    finally:
        store.close()
    print(f"Embedded {len(pending)} chunks (+{len(added)} ~{len(changed)} -{len(deleted)})")
    return {"n_added": len(added), "n_changed": len(changed), "n_deleted": len(deleted)}


def build(sparse_only: bool = False, *, incremental: bool = False) -> None:
    """Make a failed build unusable until a full rebuild succeeds."""
    if sparse_only and incremental:
        raise SystemExit("--incremental and --sparse-only are mutually exclusive")
    if not sparse_only and settings.vector_store not in STORES:
        raise SystemExit(f"Unknown VECTOR_STORE: {settings.vector_store}")
    out = settings.index_dir
    path = out / "meta.json"
    config = _dense_config()
    previous = _previous_build(path, config, incremental)
    chunks = load_chunks()
    if not chunks or len({c.chunk_id for c in chunks}) != len(chunks):
        raise SystemExit("Expected a non-empty corpus with unique chunk ids")
    print(f"{len(chunks)} chunks")

    out.mkdir(parents=True, exist_ok=True)
    meta = {"id_scheme": "chunk_id", "complete": False, "incremental": incremental}
    _write_meta(path, meta)
    if sparse_only:
        meta["sparse_only"] = True
    else:
        meta.update(config)
        meta.update(_update_dense(out, chunks, config["passage_prefix"], incremental))

    meta["chunks_sha256"] = _write_sparse(out, chunks)
    if not sparse_only:
        # Only advertise sibling stores built for exactly the same chunks and encoder.
        stores = {settings.vector_store}
        compatible = all(previous.get(k) == v for k, v in config.items() if k != "vector_store")
        if (
            previous.get("complete")
            and compatible
            and previous.get("chunks_sha256") == meta["chunks_sha256"]
        ):
            stores.update(previous.get("chunk_id_stores", []))
        meta["chunk_id_stores"] = sorted(stores)
    meta.update(n_chunks=len(chunks), corpus=corpus_refs(), built_at=datetime.now(UTC).isoformat())
    _write_meta(path, {**meta, "complete": True})
    print("Index build complete")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--sparse-only", action="store_true", help="BM25 only, no embedding model")
    mode.add_argument("--incremental", action="store_true", help="Reuse unchanged dense vectors")
    args = p.parse_args()
    build(sparse_only=args.sparse_only, incremental=args.incremental)
