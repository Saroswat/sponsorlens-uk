import json
from pathlib import Path

SOC_CASES = Path(__file__).parent.parent / "evals" / "soc_cases.jsonl"


def test_soc_cases_are_well_formed():
    cases = [
        json.loads(line)
        for line in SOC_CASES.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(cases) >= 30
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids))
    assert sum(c["vague_title"] for c in cases) >= 8
    for c in cases:
        assert set(c) >= {"id", "job_title", "duties", "expected_codes", "cascot_code"}
        assert c["job_title"] and c["duties"]
        assert c["expected_codes"] and all(len(x) == 4 and x.isdigit() for x in c["expected_codes"])
        assert c["cascot_code"] is None or (
            len(c["cascot_code"]) == 4 and c["cascot_code"].isdigit()
        )


SPONSOR_CASES = Path(__file__).parent.parent / "evals" / "cases.jsonl"
VERDICTS = {
    "licensed_match",
    "likely_match",
    "ambiguous",
    "not_found",
    "advert_excludes_sponsorship",
    "employer_unknown",
}
CATEGORIES = {
    "exact_legal_name",
    "trading_name",
    "brand_to_legal",
    "uk_suffix_variant",
    "same_name_other_town",
    "renamed_company",
    "recruiter",
    "no_sponsorship",
    "not_on_register",
}


def test_sponsor_cases_are_well_formed():
    cases = [
        json.loads(x) for x in SPONSOR_CASES.read_text(encoding="utf-8").splitlines() if x.strip()
    ]
    assert len(cases) >= 40
    assert len({c["id"] for c in cases}) == len(cases)
    assert {c["category"] for c in cases} == CATEGORIES
    for c in cases:
        assert c["expected_verdict"] in VERDICTS
        assert c["expected_verdict"] in c["acceptable_verdicts"]
        assert set(c["acceptable_verdicts"]) <= VERDICTS
        n = len(c["expected_sponsors"])
        if c["expected_verdict"] in ("licensed_match", "likely_match"):
            assert n == 1, c["id"]
        if c["expected_verdict"] == "ambiguous":
            assert n >= 2, c["id"]
        if c["expected_verdict"] in ("not_found", "employer_unknown"):
            assert n == 0, c["id"]
