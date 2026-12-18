"""Build the dense (Qdrant local) and sparse (BM25) indexes.

python -m threatlens.index.build [--sparse-only]
Outputs in data/index/: chunks.jsonl, bm25.pkl, and qdrant/ or chroma/ (VECTOR_STORE)
"""

import argparse
import hashlib
import json
import pickle
import shutil
from dataclasses import asdict

from rank_bm25 import BM25Okapi

from threatlens.chunking import chunk_document
from threatlens.config import settings
from threatlens.index import corpus_refs, embedding_prefixes, tokenize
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


def build(sparse_only: bool = False) -> None:
    out = settings.index_dir
    out.mkdir(parents=True, exist_ok=True)
    chunks = load_chunks()
    print(f"{len(chunks)} chunks")

    with (out / "chunks.jsonl").open("w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(asdict(c), ensure_ascii=False) + "\n")

    # Sparse
    bm25 = BM25Okapi([tokenize(f"{c.title} {c.text}") for c in chunks])
    with (out / "bm25.pkl").open("wb") as f:
        pickle.dump(bm25, f)
    print("BM25 index done")
    meta_path = out / "meta.json"
    if sparse_only:
        meta_path.write_text(json.dumps({"id_scheme": "chunk_id", "sparse_only": True}))
        return

    from sentence_transformers import SentenceTransformer
    from tqdm import tqdm

    from threatlens.index.vectorstore import get_store

    # Dense
    model = SentenceTransformer(settings.embedding_model)
    # start from an empty folder: a collection reset alone left stale points behind on Windows,
    # so the store held more vectors than chunks.jsonl and dense search returned dead ids
    shutil.rmtree(out / settings.vector_store, ignore_errors=True)
    store = get_store()
    try:
        store.reset(model.get_sentence_embedding_dimension())
        batch = 256
        passage_prefix = embedding_prefixes(settings.embedding_model)[1]
        for i in tqdm(range(0, len(chunks), batch), desc=f"embedding -> {settings.vector_store}"):
            part = chunks[i : i + batch]
            vecs = model.encode([passage_prefix + c.text for c in part], normalize_embeddings=True)
            metadatas = [chunk_metadata(c, settings.embedding_model, passage_prefix) for c in part]
            store.upsert([c.chunk_id for c in part], vecs, metadatas)
    finally:
        store.close()

    # Both stores share meta.json. Only mark backends already built with stable ids.
    previous = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    stores = (
        set(previous.get("chunk_id_stores", []))
        if previous.get("id_scheme") == "chunk_id"
        else set()
    )
    stores.add(settings.vector_store)
    meta = {
        "id_scheme": "chunk_id",
        "chunk_id_stores": sorted(stores),
        "embedding_model": settings.embedding_model,
        "chunk_size_words": settings.chunk_size_words,
        "chunk_overlap_words": settings.chunk_overlap_words,
        "vector_store": settings.vector_store,
        "n_chunks": len(chunks),
        "corpus": corpus_refs(),
    }
    meta_path.write_text(json.dumps(meta, indent=2))
    print("Dense index done")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--sparse-only", action="store_true", help="BM25 only, no embedding model")
    build(p.parse_args().sparse_only)
