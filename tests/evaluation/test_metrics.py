import pytest

from sponsorlens.evaluation.metrics import calibration, score_soc_runs, score_sponsor_runs


def case(id, verdict, sponsors, acceptable=None, cat="x"):
    return {
        "id": id,
        "category": cat,
        "expected_verdict": verdict,
        "acceptable_verdicts": acceptable or [verdict],
        "expected_sponsors": sponsors,
    }


CASES = [
    case("a", "licensed_match", ["Tesco Stores Limited"], cat="exact"),
    case("b", "likely_match", ["J Sainsbury Plc"], ["likely_match", "licensed_match"], cat="brand"),
    case("c", "not_found", [], cat="none"),
    case("d", "ambiguous", ["X Ltd", "X Limited"], cat="town"),
]


def test_sponsor_scoring():
    preds = {
        "a": {
            "verdict": "licensed_match",
            "confidence": 0.95,
            "sponsors": ["tesco stores limited"],
        },
        "b": {"verdict": "licensed_match", "confidence": 0.9, "sponsors": ["J Sainsbury Plc"]},
        "c": {"verdict": "likely_match", "confidence": 0.6, "sponsors": ["Wrong Ltd"]},
        "d": {"verdict": "ambiguous", "confidence": 0.5, "sponsors": ["X Ltd"]},
    }
    m = score_sponsor_runs(CASES, preds)
    assert m["n"] == 4
    assert m["verdict_accuracy"] == pytest.approx(2 / 4)  # a, d
    assert m["verdict_accuracy_lenient"] == pytest.approx(3 / 4)  # + b
    # sponsors: tp = a, b, d(X Ltd) = 3; fp = c(Wrong) = 1; fn = d(X Limited) = 1
    assert m["match_precision"] == pytest.approx(3 / 4)
    assert m["match_recall"] == pytest.approx(3 / 4)
    assert m["by_category"]["brand"] == {"n": 1, "strict": 0.0, "lenient": 1.0}
    assert m["confusion"]["not_found -> likely_match"] == 1


def test_errors_count_as_wrong():
    m = score_sponsor_runs(CASES[:1], {"a": {"error": "boom"}})
    assert m["errors"] == 1 and m["verdict_accuracy"] == 0 and m["match_recall"] == 0


def test_missing_predictions_are_skipped():
    assert score_sponsor_runs(CASES, {})["n"] == 0


def test_calibration():
    perfect = calibration([(1.0, 1), (0.0, 0)])
    assert perfect["brier"] == 0 and perfect["ece"] == 0
    over = calibration([(0.9, 0), (0.9, 0), (0.9, 1), (0.9, 1)])
    assert over["ece"] == pytest.approx(0.4)
    assert over["brier"] == pytest.approx((0.81 * 2 + 0.01 * 2) / 4)
    assert calibration([])["brier"] is None


def test_soc_scoring():
    cases = [
        {"id": "s1", "expected_codes": ["2131"], "vague_title": True, "cascot_code": "2131"},
        {"id": "s2", "expected_codes": ["2133", "2431"], "vague_title": False, "cascot_code": None},
        {"id": "s3", "expected_codes": ["5434"], "vague_title": True, "cascot_code": "5434"},
    ]
    preds = {
        "s1": {
            "codes": ["2131", "2455"],
            "eligibility_status": "eligible",
            "expected_eligibility_status": "eligible",
        },
        "s2": {"codes": ["2431", "2133"]},
        "s3": {
            "codes": ["9263", "6131", "5434"],
            "eligibility_status": "not_listed",
            "expected_eligibility_status": "transitional_only",
        },
    }
    m = score_soc_runs(cases, preds)
    assert m["top1"] == pytest.approx(2 / 3) and m["top3"] == 1
    assert m["vague_top1"] == pytest.approx(1 / 2)
    assert m["cascot_n"] == 2 and m["cascot_top1"] == pytest.approx(1 / 2) and m["cascot_top3"] == 1
    assert m["eligibility_accuracy"] == pytest.approx(1 / 2)
