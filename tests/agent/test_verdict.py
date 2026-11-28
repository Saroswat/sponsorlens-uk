import json

import pytest
from pydantic import ValidationError

from sponsorlens.agent.verdict import (
    STANDARD_CAVEATS,
    AdvertDetails,
    MatchedSponsor,
    Verdict,
    VerdictDraft,
    strict_json_schema,
)


def advert(**kw):
    base = {
        "employer_name": "Tesco Stores Ltd",
        "employer_is_recruiter": False,
        "recruiter_name": None,
        "role_title": "Data Analyst",
        "location": "Welwyn Garden City",
        "sponsorship_statement": "not_mentioned",
    }
    return AdvertDetails(**{**base, **kw})


def sponsor(name="Tesco Stores Limited"):
    return MatchedSponsor(
        organisation_name=name,
        town="Welwyn Garden City",
        county="Herts",
        routes=["Skilled Worker"],
        type_ratings=["Worker (A rating)"],
        match_score=95.0,
    )


def draft(**kw):
    base = {
        "verdict": "licensed_match",
        "confidence": 0.9,
        "advert": advert(),
        "matched_sponsors": [sponsor()],
        "companies_house": [],
        "reason": "Exact match on the register.",
        "caveats": [],
    }
    return VerdictDraft(**{**base, **kw})


def test_valid_licensed_match():
    assert draft().verdict == "licensed_match"


@pytest.mark.parametrize("confidence", [-0.1, 1.5])
def test_confidence_bounds(confidence):
    with pytest.raises(ValidationError):
        draft(confidence=confidence)


@pytest.mark.parametrize(
    ("verdict", "sponsors", "ok"),
    [
        ("licensed_match", 1, True),
        ("licensed_match", 0, False),
        ("licensed_match", 2, False),
        ("likely_match", 1, True),
        ("likely_match", 0, False),
        ("ambiguous", 2, True),
        ("ambiguous", 1, False),
        ("not_found", 0, True),
        ("not_found", 1, False),
        ("employer_unknown", 0, True),
        ("employer_unknown", 1, False),
        ("advert_excludes_sponsorship", 0, True),
        ("advert_excludes_sponsorship", 1, True),
    ],
)
def test_sponsor_count_must_fit_verdict(verdict, sponsors, ok):
    kw = {"verdict": verdict, "matched_sponsors": [sponsor(f"Org {i}") for i in range(sponsors)]}
    if verdict == "advert_excludes_sponsorship":
        kw["advert"] = advert(sponsorship_statement="excludes")
    if ok:
        draft(**kw)
    else:
        with pytest.raises(ValidationError):
            draft(**kw)


def test_excludes_verdict_needs_excludes_statement():
    with pytest.raises(ValidationError):
        draft(verdict="advert_excludes_sponsorship", advert=advert(sponsorship_statement="offers"))


def test_final_verdict_always_carries_standard_caveats():
    v = Verdict.from_draft(draft(caveats=["Model caveat"]), register_date=None)
    for caveat in STANDARD_CAVEATS:
        assert caveat in v.caveats
    assert "Model caveat" in v.caveats
    # no duplicates if the model repeats one
    again = Verdict.from_draft(draft(caveats=[STANDARD_CAVEATS[0]]), register_date=None)
    assert again.caveats.count(STANDARD_CAVEATS[0]) == 1


def test_strict_schema_is_api_compatible():
    schema = strict_json_schema(VerdictDraft)
    text = json.dumps(schema)
    for unsupported in ('"minimum"', '"maximum"', '"minLength"', '"maxLength"', '"default"'):
        assert unsupported not in text

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)


def test_strict_schema_keeps_fields_named_like_keywords():
    from pydantic import BaseModel

    class M(BaseModel):
        title: str
        default: int = 3

    schema = strict_json_schema(M)
    assert set(schema["properties"]) == {"title", "default"}
    assert schema["required"] == ["title", "default"]
    assert "default" not in schema["properties"]["default"]


def test_draft_round_trips_through_json():
    d = draft()
    assert VerdictDraft.model_validate_json(d.model_dump_json()) == d


def _soc(low=False, codes=("2131",)):
    from sponsorlens.soc.classify import SocClassification, SocPick

    return SocClassification(
        job_title="PM",
        candidates=[
            SocPick(soc_code=c, title="t", confidence=0.3 if low else 0.8, reason="r")
            for c in codes
        ],
        low_confidence=low,
        note=None,
        embeddings_used=True,
        index_version="v14",
    )


def _elig(code="2131"):
    from sponsorlens.soc.eligibility import OccupationEligibility, SalaryComparison

    return OccupationEligibility(
        soc_code=code,
        occupation_title="IT project managers",
        status="eligible",
        tables=["1"],
        salary=SalaryComparison(
            advertised_salary=60000,
            hours=None,
            counted_hours=None,
            counted_salary=60000,
            going_rate=58200,
            going_rate_pro_rated=58200,
            general_threshold=41700,
            required_salary=58200,
            meets_going_rate=True,
            meets_general_threshold=True,
            meets_both=True,
            shortfall=0,
        ),
        going_rate_text=None,
        caveats=[],
        links=[],
        appendix_published=None,
        data_retrieved="2026-11-28",
    )


def test_role_eligibility_added_from_tool_results():
    from sponsorlens.agent.verdict import ROLE_CAVEAT

    v = Verdict.from_draft(draft(), register_date=None, soc=_soc(), eligibility=[_elig()])
    assert v.soc_candidates[0].soc_code == "2131"
    assert v.occupation_eligibility.status == "eligible"
    assert v.salary_vs_going_rate.meets_both is True
    assert ROLE_CAVEAT in v.caveats


def test_low_soc_confidence_withholds_eligibility():
    from sponsorlens.agent.verdict import LOW_SOC_CONFIDENCE_CAVEAT

    v = Verdict.from_draft(draft(), register_date=None, soc=_soc(low=True), eligibility=[_elig()])
    assert v.occupation_eligibility is None and v.salary_vs_going_rate is None
    assert v.soc_low_confidence is True
    assert LOW_SOC_CONFIDENCE_CAVEAT in v.caveats


def test_eligibility_for_unproposed_code_is_ignored():
    v = Verdict.from_draft(
        draft(), register_date=None, soc=_soc(codes=("2440",)), eligibility=[_elig("2131")]
    )
    assert v.occupation_eligibility is None


def test_eligibility_without_classification_is_ignored():
    v = Verdict.from_draft(draft(), register_date=None, soc=None, eligibility=[_elig()])
    assert v.occupation_eligibility is None and v.soc_candidates == []
