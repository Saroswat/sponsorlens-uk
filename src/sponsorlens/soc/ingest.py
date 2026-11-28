"""Dated snapshots of the role-eligibility reference datasets."""

import hashlib
import json
import logging
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import insert, select, update
from sqlalchemy.orm import Session

from sponsorlens.models import OccupationRule, ReferenceSnapshot, SocIndexEntry
from sponsorlens.soc.appendix import parse_appendix, parse_thresholds
from sponsorlens.soc.coding_index import parse_coding_index
from sponsorlens.soc.sources import APPENDIX_SKILLED_OCCUPATIONS_URL

log = logging.getLogger(__name__)

CODING_INDEX = "soc_coding_index"
APPENDIX = "appendix_skilled_occupations"
_CHUNK = 5000


class SnapshotResult(BaseModel):
    dataset: str
    status: Literal["ingested", "unchanged"]
    snapshot_id: int
    row_count: int
    published: str | None = None


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def latest_reference_snapshot(session: Session, dataset: str) -> ReferenceSnapshot | None:
    return session.scalars(
        select(ReferenceSnapshot)
        .where(ReferenceSnapshot.dataset == dataset)
        .order_by(ReferenceSnapshot.id.desc())
        .limit(1)
    ).first()


def ingest_coding_index(
    session: Session,
    path: Path,
    *,
    source_url: str,
    retrieved_at: datetime,
    sha256: str | None = None,
) -> SnapshotResult:
    sha = sha256 or file_sha256(path)
    previous = latest_reference_snapshot(session, CODING_INDEX)
    if previous is not None and previous.sha256 == sha:
        return SnapshotResult(
            dataset=CODING_INDEX,
            status="unchanged",
            snapshot_id=previous.id,
            row_count=previous.row_count,
            published=previous.published,
        )
    parsed = parse_coding_index(path)
    try:
        snap = ReferenceSnapshot(
            dataset=CODING_INDEX,
            retrieved_at=retrieved_at,
            source_url=source_url,
            sha256=sha,
            published=parsed.version_label,
            row_count=len(parsed.entries),
            meta_json=json.dumps({"skipped_rows": parsed.skipped}),
        )
        session.add(snap)
        session.flush()
        rows = [
            {
                "snapshot_id": snap.id,
                "unique_id": e.unique_id,
                "soc_code": e.soc_code,
                "soc_ext_code": e.soc_ext_code,
                "title": e.title,
                "index_title": e.index_title,
                "add_qualifier": e.add_qualifier,
                "ind_qualifier": e.ind_qualifier,
                "default_flag": e.default_flag,
                "see_note": e.see_note,
                "unit_group_title": e.unit_group_title,
                "search_text": e.search_text,
            }
            for e in parsed.entries
        ]
        for i in range(0, len(rows), _CHUNK):
            session.execute(insert(SocIndexEntry), rows[i : i + _CHUNK])
        if previous is not None:  # embeddings are only needed for the current snapshot
            session.execute(
                update(SocIndexEntry)
                .where(SocIndexEntry.snapshot_id != snap.id)
                .values(embedding=None)
            )
        session.commit()
    except Exception:
        session.rollback()
        raise
    log.info("Coding index snapshot %s: %s entries (%s)", snap.id, len(rows), parsed.version_label)
    return SnapshotResult(
        dataset=CODING_INDEX,
        status="ingested",
        snapshot_id=snap.id,
        row_count=len(rows),
        published=parsed.version_label,
    )


def ingest_appendix(
    session: Session,
    appendix_occupations: dict[str, Any],
    appendix_skilled_worker: dict[str, Any],
    *,
    retrieved_at: datetime,
    source_url: str = APPENDIX_SKILLED_OCCUPATIONS_URL,
) -> SnapshotResult:
    """Store a snapshot of Appendix Skilled Occupations plus the Skilled Worker thresholds."""
    canonical = json.dumps(
        [
            appendix_occupations.get("details", {}).get("body"),
            appendix_skilled_worker.get("details", {}).get("body"),
        ],
        sort_keys=True,
    ).encode("utf-8")
    sha = hashlib.sha256(canonical).hexdigest()
    previous = latest_reference_snapshot(session, APPENDIX)
    if previous is not None and previous.sha256 == sha:
        return SnapshotResult(
            dataset=APPENDIX,
            status="unchanged",
            snapshot_id=previous.id,
            row_count=previous.row_count,
            published=previous.published,
        )
    parsed = parse_appendix(appendix_occupations)
    thresholds = parse_thresholds(appendix_skilled_worker)
    try:
        snap = ReferenceSnapshot(
            dataset=APPENDIX,
            retrieved_at=retrieved_at,
            source_url=source_url,
            sha256=sha,
            published=parsed.public_updated_at,
            row_count=len(parsed.rules),
            meta_json=json.dumps(
                {
                    "thresholds": thresholds,
                    "tables_found": parsed.tables_found,
                    "appendix_skilled_worker_updated": appendix_skilled_worker.get(
                        "public_updated_at"
                    ),
                }
            ),
        )
        session.add(snap)
        session.flush()
        session.execute(
            insert(OccupationRule),
            [{"snapshot_id": snap.id, **asdict(r)} for r in parsed.rules],
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    log.info(
        "Appendix snapshot %s: %s rules, thresholds %s", snap.id, len(parsed.rules), thresholds
    )
    return SnapshotResult(
        dataset=APPENDIX,
        status="ingested",
        snapshot_id=snap.id,
        row_count=len(parsed.rules),
        published=parsed.public_updated_at,
    )
