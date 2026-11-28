"""Local text embeddings (fastembed, BAAI/bge-small-en-v1.5; SPEC Decisions #13).

The model is loaded lazily on first use. Index embeddings are computed by the ingest job and
stored as float32 bytes on soc_index_entries; at request time only the query is embedded.
"""

from pathlib import Path
from threading import Lock
from typing import Protocol

import numpy as np
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sponsorlens.models import SocIndexEntry
from sponsorlens.soc.ingest import CODING_INDEX, latest_reference_snapshot

MODEL_NAME = "BAAI/bge-small-en-v1.5"


class Embedder(Protocol):
    def embed_documents(self, texts: list[str]) -> np.ndarray: ...
    def embed_query(self, text: str) -> np.ndarray: ...


class FastEmbedder:
    """Thread-safe lazy wrapper around fastembed. Vectors are L2-normalised float32."""

    def __init__(self, cache_dir: Path | None = None, model_name: str = MODEL_NAME) -> None:
        self._cache_dir = cache_dir
        self._model_name = model_name
        self._model = None
        self._lock = Lock()

    def _get(self):  # type: ignore[no-untyped-def]
        with self._lock:
            if self._model is None:
                from fastembed import TextEmbedding

                kwargs = {"cache_dir": str(self._cache_dir)} if self._cache_dir else {}
                self._model = TextEmbedding(self._model_name, **kwargs)
            return self._model

    @staticmethod
    def _norm(m: np.ndarray) -> np.ndarray:
        m = np.asarray(m, dtype=np.float32)
        norms = np.linalg.norm(m, axis=-1, keepdims=True)
        norms[norms == 0] = 1.0
        return m / norms

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        return self._norm(np.array(list(self._get().embed(texts, batch_size=256))))

    def embed_query(self, text: str) -> np.ndarray:
        return self._norm(np.array(list(self._get().query_embed([text])))[0])


def to_bytes(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype=np.float32).tobytes()


def from_bytes(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype=np.float32)


def compute_index_embeddings(session: Session, embedder: Embedder, batch_size: int = 512) -> int:
    """Embed current-snapshot index entries that have no embedding yet. Returns the count."""
    snap = latest_reference_snapshot(session, CODING_INDEX)
    if snap is None:
        return 0
    todo = session.execute(
        select(SocIndexEntry.id, SocIndexEntry.search_text)
        .where(SocIndexEntry.snapshot_id == snap.id, SocIndexEntry.embedding.is_(None))
        .order_by(SocIndexEntry.id)
    ).all()
    done = 0
    for i in range(0, len(todo), batch_size):
        batch = todo[i : i + batch_size]
        vectors = embedder.embed_documents([text for _id, text in batch])
        for (entry_id, _text), vec in zip(batch, vectors, strict=True):
            session.execute(
                update(SocIndexEntry)
                .where(SocIndexEntry.id == entry_id)
                .values(embedding=to_bytes(vec))
            )
        session.commit()
        done += len(batch)
    return done
