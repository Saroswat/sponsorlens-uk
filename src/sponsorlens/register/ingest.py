"""Daily ingest: discover -> download -> parse -> diff against active licences -> store.

The whole snapshot is written in one transaction, so a bad file leaves the DB untouched.
"""

import hashlib
import logging
import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel
from sqlalchemy import insert, select, update
from sqlalchemy.orm import Session, sessionmaker

from sponsorlens.models import Licence, Snapshot
from sponsorlens.register.discovery import discover_register, is_allowed_csv_url
from sponsorlens.register.parse import parse_register

log = logging.getLogger(__name__)

MAX_DOWNLOAD_BYTES = 200 * 1024 * 1024  # the real file is ~11 MB
DOWNLOAD_TIMEOUT = httpx.Timeout(120.0, connect=10.0)
_CHUNK = 5000
_RAW_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}_[0-9a-f]{12}\.csv$")


class UntrustedRegisterUrl(ValueError):
    """Refused to download from a host other than the GOV.UK asset host."""


class Downloaded(BaseModel):
    path: Path
    sha256: str
    size: int


class IngestResult(BaseModel):
    status: Literal["ingested", "unchanged"]
    snapshot_id: int
    register_date: date
    licence_count: int
    added_count: int
    removed_count: int
    duplicate_count: int = 0
    is_baseline: bool = False


def download_register(
    client: httpx.Client,
    url: str,
    raw_dir: Path,
    *,
    register_date: date | None,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
) -> Downloaded:
    """Stream the CSV to raw_dir/<date>_<sha12>.csv. Only GOV.UK asset URLs are allowed."""
    if not is_allowed_csv_url(url):
        raise UntrustedRegisterUrl(f"Refusing to download register from {url!r}")
    raw_dir.mkdir(parents=True, exist_ok=True)
    partial = raw_dir / f"download-{datetime.now(UTC):%Y%m%d%H%M%S%f}.partial"
    digest = hashlib.sha256()
    size = 0
    try:
        with client.stream("GET", url, timeout=DOWNLOAD_TIMEOUT) as resp:
            resp.raise_for_status()
            with open(partial, "wb") as f:
                for chunk in resp.iter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError(f"Register download too large (> {max_bytes} bytes)")
                    digest.update(chunk)
                    f.write(chunk)
        sha = digest.hexdigest()
        day = register_date or datetime.now(UTC).date()
        final = raw_dir / f"{day.isoformat()}_{sha[:12]}.csv"
        partial.replace(final)
    finally:
        partial.unlink(missing_ok=True)
    return Downloaded(path=final, sha256=sha, size=size)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def latest_snapshot(session: Session) -> Snapshot | None:
    return session.scalars(select(Snapshot).order_by(Snapshot.id.desc()).limit(1)).first()


def ingest_file(
    session: Session,
    path: Path,
    *,
    source_url: str,
    register_date: date,
    fetched_at: datetime,
    sha256: str | None = None,
) -> IngestResult:
    """Load one register file as a new snapshot, recording licences added and removed."""
    sha = sha256 or _file_sha256(path)
    previous = latest_snapshot(session)
    if previous is not None and previous.sha256 == sha:
        log.info("Register unchanged since snapshot %s (%s)", previous.id, previous.register_date)
        return IngestResult(
            status="unchanged",
            snapshot_id=previous.id,
            register_date=previous.register_date,
            licence_count=previous.licence_count,
            added_count=0,
            removed_count=0,
        )

    parsed = parse_register(path)  # raises RegisterSchemaError before anything is written
    incoming = {row.key: row for row in parsed.rows}
    active = dict(
        session.execute(
            select(Licence.key, Licence.id).where(Licence.removed_snapshot_id.is_(None))
        ).all()
    )
    added_keys = [k for k in incoming if k not in active]
    removed_ids = [lid for k, lid in active.items() if k not in incoming]
    is_baseline = previous is None

    try:
        snapshot = Snapshot(
            register_date=register_date,
            fetched_at=fetched_at,
            source_url=source_url,
            sha256=sha,
            row_count=parsed.raw_row_count,
            licence_count=len(incoming),
            added_count=len(added_keys),
            removed_count=len(removed_ids),
            is_baseline=is_baseline,
        )
        session.add(snapshot)
        session.flush()

        for i in range(0, len(removed_ids), _CHUNK):
            session.execute(
                update(Licence)
                .where(Licence.id.in_(removed_ids[i : i + _CHUNK]))
                .values(removed_snapshot_id=snapshot.id)
            )
        # Removals are flushed above, so re-added keys don't clash with the partial unique index.
        for i in range(0, len(added_keys), _CHUNK):
            batch = [
                {
                    "key": row.key,
                    "organisation_name": row.organisation_name,
                    "legal_name": row.legal_name,
                    "trading_name": row.trading_name,
                    "name_norm": row.name_norm,
                    "trading_name_norm": row.trading_name_norm,
                    "town": row.town,
                    "county": row.county,
                    "type_rating": row.type_rating,
                    "worker_type": row.worker_type,
                    "rating": row.rating,
                    "route": row.route,
                    "first_seen_snapshot_id": snapshot.id,
                }
                for row in (incoming[k] for k in added_keys[i : i + _CHUNK])
            ]
            session.execute(insert(Licence), batch)
        session.commit()
    except Exception:
        session.rollback()
        raise

    log.info(
        "Snapshot %s for %s: %s licences, +%s / -%s%s",
        snapshot.id,
        register_date,
        len(incoming),
        len(added_keys),
        len(removed_ids),
        " (baseline)" if is_baseline else "",
    )
    return IngestResult(
        status="ingested",
        snapshot_id=snapshot.id,
        register_date=register_date,
        licence_count=len(incoming),
        added_count=len(added_keys),
        removed_count=len(removed_ids),
        duplicate_count=parsed.duplicate_count,
        is_baseline=is_baseline,
    )


def prune_raw(raw_dir: Path, keep: int) -> list[Path]:
    """Delete all but the newest `keep` downloaded register files. Other files are left alone."""
    files = sorted(p for p in raw_dir.glob("*.csv") if p.is_file() and _RAW_NAME.match(p.name))
    doomed = files[:-keep] if keep > 0 else files
    for p in doomed:
        p.unlink()
    return doomed


def run_ingest(
    session_factory: sessionmaker[Session],
    client: httpx.Client,
    raw_dir: Path,
    *,
    keep_raw: int,
    now: datetime | None = None,
) -> IngestResult:
    """Full daily job: find today's CSV, download it, store a snapshot, prune old files."""
    fetched_at = now or datetime.now(UTC)
    found = discover_register(client)
    log.info("Register located via %s: %s", found.source, found.url)
    dl = download_register(client, found.url, raw_dir, register_date=found.register_date)
    with session_factory() as session:
        result = ingest_file(
            session,
            dl.path,
            source_url=found.url,
            register_date=found.register_date or fetched_at.date(),
            fetched_at=fetched_at,
            sha256=dl.sha256,
        )
    prune_raw(raw_dir, keep_raw)
    return result
