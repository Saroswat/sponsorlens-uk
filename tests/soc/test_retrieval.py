import hashlib
from datetime import UTC, datetime

import numpy as np
import pytest

from sponsorlens.soc.embeddings import compute_index_embeddings
from sponsorlens.soc.ingest import ingest_coding_index
from sponsorlens.soc.retrieval import clear_soc_cache, retrieve_soc_candidates

NOW = datetime(2026, 11, 28, tzinfo=UTC)
DIM = 64


class FakeEmbedder:
    """Deterministic bag-of-words hashing embedder (no model download in tests)."""

    calls = 0

    def _vec(self, text):
        v = np.zeros(DIM, dtype=np.float32)
        for word in text.lower().replace("/", " ").replace("(", " ").replace(")", " ").split():
            h = int(hashlib.md5(word.strip(",.-").encode()).hexdigest(), 16)
            v[h % DIM] += 1.0
        n = np.linalg.norm(v)
        return v / n if n else v

    def embed_documents(self, texts):
        FakeEmbedder.calls += 1
        return np.stack([self._vec(t) for t in texts])

    def embed_query(self, text):
        return self._vec(text)


@pytest.fixture
def loaded(session_factory, fixtures_dir):
    clear_soc_cache()
    with session_factory() as s:
        ingest_coding_index(
            s, fixtures_dir / "soc_coding_index_sample.xlsx", source_url="x", retrieved_at=NOW
        )
    yield session_factory
    clear_soc_cache()


def retrieve(factory, title, duties="", embedder=None, k=10):
    with factory() as s:
        return retrieve_soc_candidates(s, title, duties, embedder=embedder, k=k)


def test_fuzzy_only_without_embeddings(loaded):
    r = retrieve(loaded, "Software Developer")
    assert not r.embeddings_used
    assert r.candidates[0].soc_code == "2134"
    assert r.candidates[0].unit_group_title.startswith("Programmers")
    assert r.candidates[0].entries[0].title == "Software developer"


def test_embeddings_are_computed_once_and_stored(loaded):
    emb = FakeEmbedder()
    with loaded() as s:
        n = compute_index_embeddings(s, emb, batch_size=50)
    assert n == 104
    with loaded() as s:
        assert compute_index_embeddings(s, emb, batch_size=50) == 0  # nothing left to do


def test_duties_disambiguate_vague_title(loaded):
    emb = FakeEmbedder()
    with loaded() as s:
        compute_index_embeddings(s, emb)
    it = retrieve(
        loaded,
        "Project Manager",
        "Deliver software and IT infrastructure projects; computing systems",
        embedder=emb,
    )
    build = retrieve(
        loaded,
        "Project Manager",
        "Run building construction sites and subcontractors",
        embedder=emb,
    )
    assert it.embeddings_used and build.embeddings_used
    it_codes = [c.soc_code for c in it.candidates[:3]]
    build_codes = [c.soc_code for c in build.candidates[:3]]
    assert "2131" in it_codes
    assert "2455" in build_codes
    assert it_codes.index("2131") < (it_codes.index("2455") if "2455" in it_codes else 99)


def test_candidates_grouped_by_code_with_limited_entries(loaded):
    r = retrieve(loaded, "Project Manager", k=5)
    codes = [c.soc_code for c in r.candidates]
    assert len(codes) == len(set(codes)) <= 5
    assert all(1 <= len(c.entries) <= 3 for c in r.candidates)


def test_empty_title_and_duties(loaded):
    assert retrieve(loaded, "  ", "").candidates == []


def test_no_index_loaded(session_factory):
    clear_soc_cache()
    with session_factory() as s, pytest.raises(RuntimeError, match="coding index"):
        retrieve_soc_candidates(s, "Chef", "", embedder=None)
