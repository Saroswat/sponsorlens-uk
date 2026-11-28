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
