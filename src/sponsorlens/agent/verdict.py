"""Verdict schema.

`VerdictDraft` is what the model must produce (constrained via structured outputs, then
validated here). `Verdict` is the final object: the draft plus facts the code adds itself
(register date, mandatory caveats, role-eligibility results taken straight from tool output)
so they never depend on the model's wording.
"""

from datetime import date
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

from sponsorlens.schema import strict_json_schema
from sponsorlens.soc.classify import SocClassification, SocPick
from sponsorlens.soc.eligibility import OccupationEligibility, SalaryComparison
from sponsorlens.soc.sources import APPENDIX_SKILLED_OCCUPATIONS_PAGE, APPENDIX_SKILLED_WORKER_PAGE

__all__ = ["strict_json_schema"]

STANDARD_CAVEATS: tuple[str, ...] = (
    "Holding a sponsor licence does not mean the employer is sponsoring this particular role.",
    "This is not legal or immigration advice. "
    "Check the official GOV.UK register before relying on it.",
)
ROLE_CAVEAT = (
    "Role eligibility is indicative only - check the official GOV.UK tables: "
    f"{APPENDIX_SKILLED_OCCUPATIONS_PAGE} and {APPENDIX_SKILLED_WORKER_PAGE}"
)
LOW_SOC_CONFIDENCE_CAVEAT = (
    "We could not classify this role confidently (SOC 2020), "
    "so no role-eligibility answer is given."
)


class VerdictValue(StrEnum):
    licensed_match = "licensed_match"
    likely_match = "likely_match"
    ambiguous = "ambiguous"
    not_found = "not_found"
    advert_excludes_sponsorship = "advert_excludes_sponsorship"
    employer_unknown = "employer_unknown"


class AdvertDetails(BaseModel):
    employer_name: str | None = Field(
        description="The hiring employer as named in the advert (not the recruiter), or null."
    )
    employer_is_recruiter: bool = Field(
        description="True if the advert is posted by a recruitment agency on behalf of a client."
    )
    recruiter_name: str | None = Field(description="Recruitment agency name, if any.")
    role_title: str | None
    location: str | None = Field(description="Town/city of the role as stated in the advert.")
    sponsorship_statement: Literal["offers", "excludes", "not_mentioned", "unclear"] = Field(
        description="What the advert says about visa sponsorship."
    )


class MatchedSponsor(BaseModel):
    organisation_name: str = Field(description="Exactly as it appears on the register.")
    town: str = Field(description="Register town/city of the matched location.")
    county: str | None
    routes: list[str]
    type_ratings: list[str]
    match_score: float = Field(description="search_register score for this candidate (0-100).")


class CompaniesHouseEvidence(BaseModel):
    company_number: str
    company_name: str
    company_status: str | None
    previous_names: list[str]
    locality: str | None = Field(description="Registered office town/locality.")
    how_used: str = Field(description="One sentence on what this record showed.")


class VerdictDraft(BaseModel):
    verdict: VerdictValue
    confidence: float = Field(ge=0.0, le=1.0, description="0-1. Lower it when evidence is thin.")
    advert: AdvertDetails
    matched_sponsors: list[MatchedSponsor]
    companies_house: list[CompaniesHouseEvidence]
    reason: str = Field(description="Plain-English explanation for a job seeker, 1-4 sentences.")
    caveats: list[str] = Field(description="Specific doubts about this verdict, if any.")

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        n = len(self.matched_sponsors)
        v = self.verdict
        if v == VerdictValue.licensed_match and n != 1:
            raise ValueError("licensed_match needs exactly one matched sponsor")
        if v == VerdictValue.likely_match and n != 1:
            raise ValueError("likely_match needs exactly one matched sponsor")
        if v == VerdictValue.ambiguous and n < 2:
            raise ValueError("ambiguous needs at least two matched sponsors")
        if v in (VerdictValue.not_found, VerdictValue.employer_unknown) and n:
            raise ValueError(f"{v.value} must not list matched sponsors")
        if (
            v == VerdictValue.advert_excludes_sponsorship
            and self.advert.sponsorship_statement != "excludes"
        ):
            raise ValueError("advert_excludes_sponsorship needs sponsorship_statement='excludes'")
        return self


class Verdict(VerdictDraft):
    register_date: date | None = None
    soc_candidates: list[SocPick] = []
    soc_low_confidence: bool | None = None
    occupation_eligibility: OccupationEligibility | None = None
    salary_vs_going_rate: SalaryComparison | None = None

    @classmethod
    def from_draft(
        cls,
        draft: VerdictDraft,
        register_date: date | None,
        soc: SocClassification | None = None,
        eligibility: list[OccupationEligibility] | None = None,
    ) -> Self:
        extra: list[str] = []
        chosen: OccupationEligibility | None = None
        if soc is not None:
            if soc.low_confidence:
                extra.append(LOW_SOC_CONFIDENCE_CAVEAT)
            else:
                codes = [p.soc_code for p in soc.candidates]
                # Prefer the top-ranked code's check; only codes the classifier proposed count.
                for result in sorted(
                    eligibility or [],
                    key=lambda e: codes.index(e.soc_code) if e.soc_code in codes else 99,
                ):
                    if result.soc_code in codes:
                        chosen = result
                        break
        if chosen is not None:
            extra.append(ROLE_CAVEAT)
        caveats = list(dict.fromkeys([*draft.caveats, *extra, *STANDARD_CAVEATS]))
        return cls(
            **{**draft.model_dump(), "caveats": caveats},
            register_date=register_date,
            soc_candidates=soc.candidates if soc else [],
            soc_low_confidence=soc.low_confidence if soc else None,
            occupation_eligibility=chosen,
            salary_vs_going_rate=chosen.salary if chosen else None,
        )
