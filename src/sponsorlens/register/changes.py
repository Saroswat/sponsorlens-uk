"""Licences added and removed per snapshot, for the "recent changes" page."""

from datetime import date

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from sponsorlens.models import Licence, Snapshot


class LicenceOut(BaseModel):
    organisation_name: str
    town: str
    county: str | None
    type_rating: str
    route: str


class SnapshotChanges(BaseModel):
    snapshot_id: int
    register_date: date
    is_baseline: bool
    licence_count: int
    added_count: int
    removed_count: int
    added: list[LicenceOut]
    removed: list[LicenceOut]
    truncated: bool = False


def _licences(session: Session, condition, limit: int) -> list[LicenceOut]:  # type: ignore[no-untyped-def]
    rows = session.scalars(
        select(Licence)
        .where(condition)
        .order_by(Licence.organisation_name, Licence.town)
        .limit(limit)
    )
    return [
        LicenceOut(
            organisation_name=r.organisation_name,
            town=r.town,
            county=r.county,
            type_rating=r.type_rating,
            route=r.route,
        )
        for r in rows
    ]


def recent_changes(
    session: Session, snapshots: int = 7, per_snapshot: int = 500
) -> list[SnapshotChanges]:
    """Newest first. The baseline snapshot is listed without its (non-)changes."""
    snaps = session.scalars(select(Snapshot).order_by(Snapshot.id.desc()).limit(snapshots)).all()
    out = []
    for s in snaps:
        if s.is_baseline:
            added, removed = [], []
        else:
            added = _licences(session, Licence.first_seen_snapshot_id == s.id, per_snapshot)
            removed = _licences(session, Licence.removed_snapshot_id == s.id, per_snapshot)
        out.append(
            SnapshotChanges(
                snapshot_id=s.id,
                register_date=s.register_date,
                is_baseline=s.is_baseline,
                licence_count=s.licence_count,
                added_count=0 if s.is_baseline else s.added_count,
                removed_count=s.removed_count,
                added=added,
                removed=removed,
                truncated=not s.is_baseline
                and (s.added_count > per_snapshot or s.removed_count > per_snapshot),
            )
        )
    return out
