import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from sponsorlens.models import OccupationRule, ReferenceSnapshot
from sponsorlens.soc.appendix import (
    AppendixSchemaError,
    parse_appendix,
    parse_money,
    parse_thresholds,
)
from sponsorlens.soc.ingest import ingest_appendix

NOW = datetime(2026, 11, 28, tzinfo=UTC)


@pytest.fixture
def aso(fixtures_dir):
    return json.loads(
        (fixtures_dir / "appendix_skilled_occupations.json").read_text(encoding="utf-8")
    )


@pytest.fixture
def asw(fixtures_dir):
    return json.loads((fixtures_dir / "appendix_skilled_worker.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("text", "annual", "hourly"),
    [
        ("£88,100\n(£45.18 per hour)", 88100, 45.18),
        ("£24,071", 24071, None),
        ("Instructor: £24,048.75", 24048, None),
        ("Not applicable", None, None),
        ("See relevant pay band in Table 4", None, None),
        ("", None, None),
    ],
)
def test_parse_money(text, annual, hourly):
    assert parse_money(text) == (annual, hourly)


def test_parse_real_tables(aso):
    parsed = parse_appendix(aso)
    assert parsed.public_updated_at == "2025-11-11T12:41:03+00:00"
    tables = {r.table_id for r in parsed.rules}
    assert {"1", "1a", "2", "2aa", "2a", "2b", "3", "3a", "6"} <= tables

    ceo = next(r for r in parsed.rules if r.table_id == "1" and r.soc_code == "1111")
    assert ceo.occupation_title == "Chief executives and senior officials"
    assert (ceo.going_rate, ceo.going_rate_hourly) == (88100, 45.18)
    assert (ceo.rate_90, ceo.rate_80, ceo.rate_70) == (79300, 70400, 61600)
    assert ceo.phd_points is True
    assert "Chief executives" in ceo.example_titles

    t2 = next(r for r in parsed.rules if r.table_id == "2" and r.soc_code == "1111")
    assert t2.going_rate == 60000

    health = [r for r in parsed.rules if r.table_id == "3"]
    assert health and all(r.going_rate is None and r.going_rate_text for r in health)

    not_eligible = [r for r in parsed.rules if r.table_id == "6"]
    assert not_eligible and all(r.going_rate is None for r in not_eligible)
    assert all(len(r.soc_code) == 4 and r.soc_code.isdigit() for r in parsed.rules)


def test_parse_thresholds(asw):
    thresholds = parse_thresholds(asw)
    assert thresholds["A"] == 41700
    assert thresholds["E"] == 33400
    assert thresholds["F"] == 31300


def test_missing_table_1_fails_loudly(aso):
    aso["details"]["body"] = aso["details"]["body"].replace("Table 1:", "Table 99:")
    with pytest.raises(AppendixSchemaError, match="Table 1"):
        parse_appendix(aso)


def test_renamed_going_rate_column_fails_loudly(aso):
    aso["details"]["body"] = aso["details"]["body"].replace("Going rate (SW", "Salary floor (SW")
    with pytest.raises(AppendixSchemaError):
        parse_appendix(aso)


def test_thresholds_missing_option_a_fails(asw):
    asw["details"]["body"] = asw["details"]["body"].replace("41,700", "")
    with pytest.raises(AppendixSchemaError):
        parse_thresholds(asw)


def test_ingest_appendix_snapshot(session_factory, aso, asw):
    with session_factory() as s:
        first = ingest_appendix(s, aso, asw, retrieved_at=NOW)
    with session_factory() as s:
        again = ingest_appendix(s, aso, asw, retrieved_at=NOW)
    assert first.status == "ingested" and again.status == "unchanged"
    with session_factory() as s:
        snap = s.get(ReferenceSnapshot, first.snapshot_id)
        assert snap.dataset == "appendix_skilled_occupations"
        assert snap.retrieved_at.date() == NOW.date()
        meta = json.loads(snap.meta_json)
        assert meta["thresholds"]["A"] == 41700
        assert meta["appendix_skilled_worker_updated"] == asw["public_updated_at"]
        assert s.scalar(select(func.count()).select_from(OccupationRule)) == first.row_count
