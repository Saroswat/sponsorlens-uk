from datetime import UTC, date, datetime

import pytest

from sponsorlens.evaluation import runner
from sponsorlens.register.ingest import ingest_file
from sponsorlens.search import clear_index_cache

CASES = [
    {
        "id": "a",
        "category": "exact_legal_name",
        "advert": "Analyst - Tesco Stores Ltd, Welwyn Garden City.",
        "advert_employer": "Tesco Stores Ltd",
        "expected_verdict": "licensed_match",
        "acceptable_verdicts": ["licensed_match"],
        "expected_sponsors": ["Tesco Stores Limited"],
    },
    {
        "id": "b",
        "category": "not_on_register",
        "advert": "Baker - Bluebell Artisan Bakery Ltd, Leeds.",
        "advert_employer": "Bluebell Artisan Bakery Ltd",
        "expected_verdict": "not_found",
        "acceptable_verdicts": ["not_found"],
        "expected_sponsors": [],
    },
]


@pytest.fixture
def sf(session_factory, sample_csv):
    clear_index_cache()
    with session_factory() as s:
        ingest_file(
            s,
            sample_csv,
            source_url="x",
            register_date=date(2026, 11, 27),
            fetched_at=datetime(2026, 11, 28, tzinfo=UTC),
        )
    yield session_factory
    clear_index_cache()


def test_baseline_run_and_report(sf, tmp_path):
    result = runner.run_system(
        "baseline", CASES, lambda c: runner.predict_baseline(sf, c, oracle=False)
    )
    assert result["n"] == 2 and result["cost_usd"] == 0
    runner.save_result(result, tmp_path, runner.data_meta(sf))

    report = runner.build_report(CASES, [], tmp_path)
    assert "Fuzzy-only baseline (regex extraction)" in report
    assert "| 2 | 100% | 100% |" in report
    assert "Register date: 2026-11-27" in report
    assert "_No SOC results yet._" in report


def test_paid_run_can_be_cancelled_after_first_case():
    calls = []

    def predict(case):
        calls.append(case["id"])
        return {"verdict": "not_found", "confidence": 0.5, "sponsors": [], "cost_usd": 0.05}

    seen = {}

    def refuse(estimate, n):
        seen["estimate"], seen["n"] = estimate, n
        return False

    with pytest.raises(SystemExit):
        runner.run_system("agent", CASES, predict, confirm_cost=refuse)
    assert calls == ["a"]
    assert seen == {"estimate": pytest.approx(0.10), "n": 2}


def test_non_interactive_confirm_refuses(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert runner.interactive_confirm(1.23, 50) is False
    assert "--yes" in capsys.readouterr().out
