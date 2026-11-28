import json
from datetime import UTC, datetime

import pytest

from sponsorlens.soc.eligibility import EligibilityDataMissing, check_occupation_eligibility
from sponsorlens.soc.ingest import ingest_appendix

NOW = datetime(2026, 11, 28, tzinfo=UTC)


@pytest.fixture
def loaded(session_factory, fixtures_dir):
    aso = json.loads(
        (fixtures_dir / "appendix_skilled_occupations.json").read_text(encoding="utf-8")
    )
    asw = json.loads((fixtures_dir / "appendix_skilled_worker.json").read_text(encoding="utf-8"))
    with session_factory() as s:
        ingest_appendix(s, aso, asw, retrieved_at=NOW)
    return session_factory


def check(factory, code, salary=None, hours=None):
    with factory() as s:
        return check_occupation_eligibility(s, code, salary=salary, hours=hours)


def test_table_1_code_meets_both_thresholds(loaded):
    r = check(loaded, "2131", salary=60000)
    assert r.status == "eligible"
    assert r.tables == ["1", "2"]
    assert r.occupation_title == "IT project managers"
    s = r.salary
    assert s.going_rate == 58200 and s.general_threshold == 41700
    assert s.meets_going_rate and s.meets_general_threshold and s.meets_both
    assert s.required_salary == 58200
    assert r.data_retrieved == "2026-11-28"
    assert any("indicative" in c.lower() for c in r.caveats)
    assert any("gov.uk" in link for link in r.links)


def test_below_going_rate(loaded):
    s = check(loaded, "2131", salary=50000).salary
    assert not s.meets_going_rate and s.meets_general_threshold and not s.meets_both
    assert s.shortfall == 8200


def test_part_time_pro_rates_going_rate_not_general_threshold(loaded):
    s = check(loaded, "2131", salary=30000, hours=20).salary
    assert s.going_rate_pro_rated == pytest.approx(31040.0)
    assert not s.meets_going_rate
    assert not s.meets_general_threshold  # £41,700 is an annual minimum


def test_hours_over_48_are_capped(loaded):
    s = check(loaded, "2131", salary=70000, hours=60).salary
    assert s.counted_hours == 48
    assert s.counted_salary == pytest.approx(56000.0)
    assert s.going_rate_pro_rated == pytest.approx(74496.0)
    assert not s.meets_going_rate


def test_no_salary_gives_rates_only(loaded):
    r = check(loaded, "2131")
    assert r.status == "eligible"
    assert r.salary.advertised_salary is None and r.salary.meets_both is None
    assert r.salary.going_rate == 58200


def test_transitional_only_occupation(loaded):
    r = check(loaded, "5434", salary=35000)
    assert r.status == "transitional_only"
    assert "1a" in r.tables
    assert any("shortage" in c.lower() for c in r.caveats)


def test_not_eligible_table_6(loaded):
    r = check(loaded, "1112")
    assert r.status == "not_eligible"
    assert r.tables == ["6"]


def test_pay_scale_occupation(loaded):
    r = check(loaded, "2211")
    assert r.status == "eligible_pay_scale"
    assert r.salary.going_rate is None
    assert r.going_rate_text


def test_unlisted_code(loaded):
    r = check(loaded, "9999")
    assert r.status == "not_listed"


@pytest.mark.parametrize("code", ["213", "21310", "abcd", ""])
def test_invalid_code(loaded, code):
    with pytest.raises(ValueError):
        check(loaded, code)


def test_no_data_loaded(session_factory):
    with pytest.raises(EligibilityDataMissing):
        check(session_factory, "2131")
