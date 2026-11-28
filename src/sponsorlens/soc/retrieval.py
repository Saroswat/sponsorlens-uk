"""SOC candidate retrieval: fuzzy title match + semantic search over title and duties, fused by
reciprocal rank and grouped by SOC 2020 unit group. The model then picks from these."""

from dataclasses import dataclass
from threading import Lock

import numpy as np
from pydantic import BaseModel
from rapidfuzz import fuzz, process
from sqlalchemy import select
from sqlalchemy.orm import Session

from sponsorlens.models import SocIndexEntry
from sponsorlens.soc.embeddings import Embedder, from_bytes
from sponsorlens.soc.ingest import CODING_INDEX, latest_reference_snapshot

PER_METHOD = 40
RRF_K = 60
MAX_ENTRIES_PER_CODE = 3
MAX_DUTIES_CHARS = 1500


class IndexMatch(BaseModel):
    title: str
    add_qualifier: str | None
    ind_qualifier: str | None
    fuzzy_score: float | None
    semantic_score: float | None


class SocCandidateCode(BaseModel):
    soc_code: str
    unit_group_title: str
    score: float  # fused rank score (relative only)
    entries: list[IndexMatch]


class SocRetrieval(BaseModel):
    job_title: str
    embeddings_used: bool
    index_version: str | None
    candidates: list[SocCandidateCode]


@dataclass
class _SocIndex:
    snapshot_id: int
    version: str | None
    titles: list[str]
    titles_lower: list[str]
    codes: list[str]
    groups: list[str]
    add: list[str | None]
    ind: list[str | None]
    matrix: np.ndarray | None  # rows aligned with titles, or None if not embedded


_cache: dict[str, _SocIndex] = {}
_lock = Lock()


def clear_soc_cache() -> None:
    with _lock:
        _cache.clear()


def _load(session: Session) -> _SocIndex:
    snap = latest_reference_snapshot(session, CODING_INDEX)
    if snap is None:
        raise RuntimeError("The SOC coding index has not been ingested yet")
    key = str(session.get_bind().url)
    with _lock:
        cached = _cache.get(key)
        if cached and cached.snapshot_id == snap.id and cached.matrix is not None:
            return cached
    rows = session.execute(
        select(
            SocIndexEntry.title,
            SocIndexEntry.soc_code,
            SocIndexEntry.unit_group_title,
            SocIndexEntry.add_qualifier,
            SocIndexEntry.ind_qualifier,
            SocIndexEntry.embedding,
        )
        .where(SocIndexEntry.snapshot_id == snap.id)
        .order_by(SocIndexEntry.id)
    ).all()
    embedded = all(r.embedding is not None for r in rows) and rows
    index = _SocIndex(
        snapshot_id=snap.id,
        version=snap.published,
        titles=[r.title for r in rows],
        titles_lower=[r.title.lower() for r in rows],
        codes=[r.soc_code for r in rows],
        groups=[r.unit_group_title for r in rows],
        add=[r.add_qualifier for r in rows],
        ind=[r.ind_qualifier for r in rows],
        matrix=np.stack([from_bytes(r.embedding) for r in rows]) if embedded else None,
    )
    with _lock:
        _cache[key] = index
    return index


def retrieve_soc_candidates(
    session: Session,
    job_title: str,
    duties: str = "",
    *,
    embedder: Embedder | None,
    k: int = 10,
) -> SocRetrieval:
    index = _load(session)
    title = " ".join((job_title or "").split())
    duties = " ".join((duties or "").split())[:MAX_DUTIES_CHARS]
    result = SocRetrieval(
        job_title=title, embeddings_used=False, index_version=index.version, candidates=[]
    )
    if not title and not duties:
        return result

    fused: dict[int, float] = {}
    fuzzy_scores: dict[int, float] = {}
    semantic_scores: dict[int, float] = {}
    if title:
        for rank, (_t, score, i) in enumerate(
            process.extract(title.lower(), index.titles_lower, scorer=fuzz.WRatio, limit=PER_METHOD)
        ):
            fuzzy_scores[i] = float(score)
            fused[i] = fused.get(i, 0.0) + 1.0 / (RRF_K + rank)
    if embedder is not None and index.matrix is not None:
        # One query of title + duties. (A separate duties-only query was tried on real data and
        # made vague-title cases worse, so it was dropped.)
        query = f"{title}. {duties}" if duties and title else (title or duties)
        sims = index.matrix @ embedder.embed_query(query)
        top = np.argsort(-sims)[:PER_METHOD]
        for rank, i in enumerate(top):
            i = int(i)
            semantic_scores[i] = float(sims[i])
            fused[i] = fused.get(i, 0.0) + 1.0 / (RRF_K + rank)
        result.embeddings_used = True

    by_code: dict[str, SocCandidateCode] = {}
    for i, score in sorted(fused.items(), key=lambda kv: -kv[1]):
        code = index.codes[i]
        cand = by_code.get(code)
        if cand is None:
            if len(by_code) >= k:
                continue
            cand = by_code[code] = SocCandidateCode(
                soc_code=code, unit_group_title=index.groups[i], score=0.0, entries=[]
            )
        # Best entry decides (iteration is best-first); summing would favour codes that merely
        # have many index titles.
        cand.score = max(cand.score, score)
        if len(cand.entries) < MAX_ENTRIES_PER_CODE:
            cand.entries.append(
                IndexMatch(
                    title=index.titles[i],
                    add_qualifier=index.add[i],
                    ind_qualifier=index.ind[i],
                    fuzzy_score=fuzzy_scores.get(i),
                    semantic_score=round(semantic_scores[i], 4) if i in semantic_scores else None,
                )
            )
    result.candidates = sorted(by_code.values(), key=lambda c: -c.score)
    for c in result.candidates:
        c.score = round(c.score, 5)
    return result
