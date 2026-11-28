import csv
import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import func, select

from sponsorlens.models import Licence, Snapshot
from sponsorlens.register.changes import recent_changes
from sponsorlens.register.discovery import CONTENT_API_URL
from sponsorlens.register.ingest import (
    UntrustedRegisterUrl,
    download_register,
    ingest_file,
    prune_raw,
    run_ingest,
)
from sponsorlens.register.parse import RegisterSchemaError

FETCHED = datetime(2026, 11, 28, 6, 0, tzinfo=UTC)
CSV_URL = (
    "https://assets.publishing.service.gov.uk/media/6b095b82c29db7468056c17e/"
    "SP_-_Worker_and_Temporary_Worker_Web_Register_-_2026-11-27.csv"
)


def read_rows(path: Path) -> tuple[list[str], list[list[str]]]:
    with open(path, newline="", encoding="utf-8") as f:
        r = csv.reader(f)
        return next(r), list(r)


def write_rows(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return path


@pytest.fixture
def day2_csv(sample_csv, tmp_path) -> Path:
    """Day 2: Deloitte gone, a new sponsor added, Tesco Personal Finance's Skilled Worker
    licence downgraded from A to B."""
    header, rows = read_rows(sample_csv)
    out = []
    for row in rows:
        if row[0] == "Deloitte LLP":
            continue
        if row[0] == "Tesco Personal Finance plc" and row[4] == "Skilled Worker":
            row = [*row[:3], "Worker (B rating)", row[4]]
        out.append(row)
    out.append(
        ["Newco Widgets Ltd", "Leeds", "West Yorkshire", "Worker (A rating)", "Skilled Worker"]
    )
    return write_rows(tmp_path / "day2.csv", header, out)


def ingest(session_factory, path: Path, day: date):
    with session_factory() as session:
        return ingest_file(
            session,
            path,
            source_url=f"https://example/{day}.csv",
            register_date=day,
            fetched_at=FETCHED,
        )


def active_names(session_factory) -> set[str]:
    with session_factory() as s:
        return set(
            s.scalars(
                select(Licence.organisation_name).where(Licence.removed_snapshot_id.is_(None))
            )
        )


def test_first_ingest_is_baseline(session_factory, sample_csv):
    result = ingest(session_factory, sample_csv, date(2026, 11, 27))

    assert result.status == "ingested"
    assert result.is_baseline
    assert result.licence_count == 42
    assert result.duplicate_count == 6
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Licence)) == 42
        snap = s.get(Snapshot, result.snapshot_id)
        assert snap.row_count == 48
        assert snap.sha256 == hashlib.sha256(sample_csv.read_bytes()).hexdigest()


def test_same_file_twice_is_unchanged(session_factory, sample_csv):
    first = ingest(session_factory, sample_csv, date(2026, 11, 27))
    second = ingest(session_factory, sample_csv, date(2026, 11, 28))

    assert second.status == "unchanged"
    assert second.snapshot_id == first.snapshot_id
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Snapshot)) == 1


def test_diff_between_days(session_factory, sample_csv, day2_csv):
    ingest(session_factory, sample_csv, date(2026, 11, 27))
    result = ingest(session_factory, day2_csv, date(2026, 11, 28))

    assert result.status == "ingested"
    assert not result.is_baseline
    assert result.added_count == 2  # Newco + TPF (B rating)
    assert result.removed_count == 3  # 2 Deloitte routes + TPF (A rating)
    assert result.licence_count == 41

    names = active_names(session_factory)
    assert "Deloitte LLP" not in names
    assert "Newco Widgets Ltd" in names
    with session_factory() as s:
        tpf = s.scalars(
            select(Licence.rating).where(
                Licence.organisation_name == "Tesco Personal Finance plc",
                Licence.route == "Skilled Worker",
                Licence.removed_snapshot_id.is_(None),
            )
        ).all()
        assert tpf == ["B"]
        # history is kept
        assert s.scalar(select(func.count()).select_from(Licence)) == 44


def test_recent_changes(session_factory, sample_csv, day2_csv):
    ingest(session_factory, sample_csv, date(2026, 11, 27))
    ingest(session_factory, day2_csv, date(2026, 11, 28))

    with session_factory() as s:
        changes = recent_changes(s, snapshots=5)

    assert [c.register_date for c in changes] == [date(2026, 11, 28), date(2026, 11, 27)]
    latest, baseline = changes
    assert {lic.organisation_name for lic in latest.added} == {
        "Newco Widgets Ltd",
        "Tesco Personal Finance plc",
    }
    assert sorted(lic.organisation_name for lic in latest.removed) == [
        "Deloitte LLP",
        "Deloitte LLP",
        "Tesco Personal Finance plc",
    ]
    # the baseline is listed but its "additions" are not shown as changes
    assert baseline.is_baseline
    assert baseline.added == [] and baseline.removed == []
    assert json.dumps(latest.model_dump(mode="json"))  # serialisable for the web page / API


def test_reverting_to_an_older_file_is_a_change(session_factory, sample_csv, day2_csv):
    """'Unchanged' means identical to the *latest* snapshot, not to any earlier one."""
    ingest(session_factory, sample_csv, date(2026, 11, 27))
    ingest(session_factory, day2_csv, date(2026, 11, 28))
    back = ingest(session_factory, sample_csv, date(2026, 11, 29))

    assert back.status == "ingested"
    assert back.added_count == 3 and back.removed_count == 2
    assert "Deloitte LLP" in active_names(session_factory)
    assert "Newco Widgets Ltd" not in active_names(session_factory)


def test_licence_returns_with_new_file(session_factory, sample_csv, day2_csv, tmp_path):
    ingest(session_factory, sample_csv, date(2026, 11, 27))
    ingest(session_factory, day2_csv, date(2026, 11, 28))
    header, rows = read_rows(sample_csv)
    rows.append(["Brand New Ltd", "York", "", "Worker (A rating)", "Skilled Worker"])
    day3 = write_rows(tmp_path / "day3.csv", header, rows)

    result = ingest(session_factory, day3, date(2026, 11, 29))

    assert result.status == "ingested"
    assert "Deloitte LLP" in active_names(session_factory)
    with session_factory() as s:
        deloitte = s.scalars(
            select(Licence).where(Licence.organisation_name == "Deloitte LLP")
        ).all()
        assert len(deloitte) == 4  # 2 removed rows kept as history + 2 new active rows


def test_bad_file_writes_nothing(session_factory, sample_csv, tmp_path):
    ingest(session_factory, sample_csv, date(2026, 11, 27))
    bad = write_rows(tmp_path / "bad.csv", ["Organisation", "Town"], [["x", "y"]])

    with pytest.raises(RegisterSchemaError):
        ingest(session_factory, bad, date(2026, 11, 28))

    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(Snapshot)) == 1
        assert s.scalar(select(func.count()).select_from(Licence)) == 42


@respx.mock
def test_download_register(tmp_path, sample_csv):
    body = sample_csv.read_bytes()
    respx.get(CSV_URL).respond(content=body, headers={"content-type": "text/csv"})

    with httpx.Client() as client:
        dl = download_register(client, CSV_URL, tmp_path, register_date=date(2026, 11, 27))

    assert dl.sha256 == hashlib.sha256(body).hexdigest()
    assert dl.path.name == f"2026-11-27_{dl.sha256[:12]}.csv"
    assert dl.path.read_bytes() == body
    assert not list(tmp_path.glob("*.partial"))


def test_download_rejects_untrusted_host(tmp_path):
    with httpx.Client() as client, pytest.raises(UntrustedRegisterUrl):
        download_register(client, "https://evil.example.com/r.csv", tmp_path, register_date=None)


@respx.mock
def test_download_enforces_size_limit(tmp_path):
    respx.get(CSV_URL).respond(content=b"x" * 2048)
    with httpx.Client() as client, pytest.raises(ValueError, match="too large"):
        download_register(client, CSV_URL, tmp_path, register_date=None, max_bytes=1024)
    assert not list(tmp_path.iterdir())


def test_prune_raw_keeps_newest(tmp_path):
    names = [f"2026-11-{d:02d}_{'a' * 12}.csv" for d in range(20, 28)]
    for n in names:
        (tmp_path / n).write_text("x")
    (tmp_path / "notes.txt").write_text("keep me")
    (tmp_path / "probe").mkdir()

    deleted = prune_raw(tmp_path, keep=3)

    assert sorted(p.name for p in tmp_path.glob("*.csv")) == names[-3:]
    assert len(deleted) == 5
    assert (tmp_path / "notes.txt").exists() and (tmp_path / "probe").exists()


@respx.mock
def test_run_ingest_end_to_end(session_factory, sample_csv, fixtures_dir, tmp_path):
    respx.get(CONTENT_API_URL).respond(
        json=json.loads((fixtures_dir / "content_api.json").read_text(encoding="utf-8"))
    )
    respx.get(CSV_URL).respond(content=sample_csv.read_bytes())

    with httpx.Client() as client:
        first = run_ingest(session_factory, client, tmp_path, keep_raw=5, now=FETCHED)
        second = run_ingest(session_factory, client, tmp_path, keep_raw=5, now=FETCHED)

    assert first.status == "ingested"
    assert first.register_date == date(2026, 11, 27)
    assert second.status == "unchanged"
    with session_factory() as s:
        snap = s.scalars(select(Snapshot)).one()
        assert snap.source_url == CSV_URL
