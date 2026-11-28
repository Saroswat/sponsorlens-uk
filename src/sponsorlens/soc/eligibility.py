"""Indicative occupation eligibility and salary check against Appendix Skilled Occupations.

Assumes a NEW Skilled Worker applicant on the standard points option A: salary must meet both
the general threshold (option A, annual, not pro-rated) and the Table 1 going rate (quoted for
37.5 hours a week, pro-rated to the advertised hours). Hours over 48 a week are not counted
(Appendix Skilled Worker SW 14.3). Other options (PhD, new entrant, Immigration Salary List),
shortage lists and pay-scale occupations are flagged, not decided.
"""

import json
import re
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from sponsorlens.models import OccupationRule
from sponsorlens.soc.ingest import APPENDIX, latest_reference_snapshot
from sponsorlens.soc.sources import APPENDIX_SKILLED_OCCUPATIONS_PAGE, APPENDIX_SKILLED_WORKER_PAGE

STANDARD_HOURS = 37.5
MAX_COUNTED_HOURS = 48.0
TRANSITIONAL_TABLES = {"1a", "2a", "2aa", "2b", "3a"}
_SOC = re.compile(r"^\d{4}$")

Status = Literal[
    "eligible", "eligible_pay_scale", "transitional_only", "not_eligible", "not_listed"
]


class EligibilityDataMissing(RuntimeError):
    pass


class SalaryComparison(BaseModel):
    advertised_salary: float | None
    hours: float | None
    counted_hours: float | None
    counted_salary: float | None
    going_rate: int | None  # Table 1, 37.5h week
    going_rate_pro_rated: float | None
    general_threshold: int | None
    required_salary: float | None
    meets_going_rate: bool | None
    meets_general_threshold: bool | None
    meets_both: bool | None
    shortfall: float | None


class OccupationEligibility(BaseModel):
    soc_code: str
    occupation_title: str | None
    status: Status
    tables: list[str]
    salary: SalaryComparison
    going_rate_text: str | None
    caveats: list[str]
    links: list[str]
    appendix_published: str | None
    data_retrieved: str


def _round(x: float | None) -> float | None:
    return None if x is None else round(x, 2)


def check_occupation_eligibility(
    session: Session, soc_code: str, salary: float | None = None, hours: float | None = None
) -> OccupationEligibility:
    code = (soc_code or "").strip()
    if not _SOC.match(code):
        raise ValueError(f"SOC 2020 code must be 4 digits, got {soc_code!r}")
    snap = latest_reference_snapshot(session, APPENDIX)
    if snap is None:
        raise EligibilityDataMissing("Appendix Skilled Occupations has not been ingested yet")
    meta = json.loads(snap.meta_json or "{}")
    threshold = (meta.get("thresholds") or {}).get("A")
    rules = session.scalars(
        select(OccupationRule)
        .where(OccupationRule.snapshot_id == snap.id, OccupationRule.soc_code == code)
        .order_by(OccupationRule.id)
    ).all()
    tables = list(dict.fromkeys(r.table_id for r in rules))
    by_table = {r.table_id: r for r in rules}
    title = rules[0].occupation_title if rules else None

    caveats = [
        "Indicative only - check the official GOV.UK tables before relying on this.",
        "Assumes a new Skilled Worker applicant on the standard salary option (A).",
    ]
    going_rate_text = None
    if "6" in tables:
        status: Status = "not_eligible"
    elif "1" in tables:
        status = "eligible"
    elif "3" in tables:
        status = "eligible_pay_scale"
        going_rate_text = by_table["3"].going_rate_text
        caveats.append(
            "The going rate for this occupation depends on the national pay scale grade."
        )
    elif set(tables) & TRANSITIONAL_TABLES:
        status = "transitional_only"
        caveats.append(
            "This occupation is listed only for applicants who already held permission before "
            "22 July 2025. A new applicant can generally be sponsored for it only if the role "
            "is on the Temporary Shortage List."
        )
        going_rate_text = next(
            (by_table[t].going_rate_text for t in tables if by_table[t].going_rate_text), None
        )
    else:
        status = "not_listed"
        caveats.append("This SOC code does not appear in Appendix Skilled Occupations.")

    t1 = by_table.get("1")
    going_rate = t1.going_rate if t1 else None
    counted_hours = min(hours, MAX_COUNTED_HOURS) if hours else None
    counted_salary = None
    if salary is not None:
        counted_salary = (
            salary * counted_hours / hours if hours and hours > MAX_COUNTED_HOURS else salary
        )
    pro_rated = None
    if going_rate is not None:
        pro_rated = (
            going_rate * (counted_hours / STANDARD_HOURS) if counted_hours else float(going_rate)
        )

    meets_rate = meets_threshold = meets_both = None
    required = shortfall = None
    if pro_rated is not None and threshold is not None:
        required = max(float(threshold), pro_rated)
    if counted_salary is not None and pro_rated is not None and threshold is not None:
        meets_rate = counted_salary >= pro_rated
        meets_threshold = counted_salary >= threshold
        meets_both = meets_rate and meets_threshold
        shortfall = max(0.0, required - counted_salary) if required is not None else None
    if salary is not None and hours is None:
        caveats.append("Weekly hours not given: compared as a 37.5-hour week.")
    if status == "eligible" and meets_both is False:
        caveats.append(
            "Lower salary options exist (e.g. new entrants, PhD holders, Immigration Salary List) "
            "that this check does not assess."
        )

    return OccupationEligibility(
        soc_code=code,
        occupation_title=title,
        status=status,
        tables=tables,
        salary=SalaryComparison(
            advertised_salary=salary,
            hours=hours,
            counted_hours=counted_hours,
            counted_salary=_round(counted_salary),
            going_rate=going_rate,
            going_rate_pro_rated=_round(pro_rated),
            general_threshold=threshold,
            required_salary=_round(required),
            meets_going_rate=meets_rate,
            meets_general_threshold=meets_threshold,
            meets_both=meets_both,
            shortfall=_round(shortfall),
        ),
        going_rate_text=going_rate_text,
        caveats=caveats,
        links=[APPENDIX_SKILLED_OCCUPATIONS_PAGE, APPENDIX_SKILLED_WORKER_PAGE],
        appendix_published=snap.published,
        data_retrieved=snap.retrieved_at.date().isoformat(),
    )
