"""Agent tools: typed inputs, strict JSON-schema definitions, and a dispatcher that always
returns JSON (errors included) so the model can recover instead of the loop crashing."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session, sessionmaker

from sponsorlens.companies_house import (
    CompaniesHouseClient,
    CompaniesHouseError,
    CompaniesHouseNotConfigured,
)
from sponsorlens.fetch_advert import fetch_advert
from sponsorlens.schema import strict_json_schema
from sponsorlens.search import search_register
from sponsorlens.soc.classify import SocClassification, classify_soc
from sponsorlens.soc.eligibility import (
    EligibilityDataMissing,
    OccupationEligibility,
    check_occupation_eligibility,
)

MAX_REGISTER_RESULTS = 20
MAX_LOCATIONS_PER_CANDIDATE = 8


class SearchRegisterInput(BaseModel):
    name: str = Field(description="Employer name to look up (legal or trading name).")
    town: str | None = Field(description="Town/city from the advert, or null.")
    limit: int | None = Field(description="Max candidates (default 10, max 20), or null.")


class CompaniesHouseSearchInput(BaseModel):
    query: str = Field(description="Company name to search for on Companies House.")


class CompaniesHouseProfileInput(BaseModel):
    company_number: str = Field(description="8-character Companies House number, e.g. 00519500.")


class FetchAdvertInput(BaseModel):
    url: str = Field(description="A URL the user supplied in their message. No other URLs.")


class ClassifySocInput(BaseModel):
    job_title: str = Field(description="Job title as written in the advert.")
    duties_text: str = Field(
        description="The advert's duties/responsibilities (and key requirements), verbatim or "
        "closely summarised. Essential for vague titles."
    )


class CheckEligibilityInput(BaseModel):
    soc_code: str = Field(description="4-digit SOC 2020 code chosen from classify_soc results.")
    salary: float | None = Field(
        description="Advertised ANNUAL salary in GBP (use the lower end of a range; convert "
        "hourly/daily pay to annual), or null if not stated."
    )
    hours: float | None = Field(description="Weekly hours if stated, else null.")


@dataclass
class ToolContext:
    session_factory: sessionmaker[Session]
    companies_house: CompaniesHouseClient
    http: httpx.Client | None = None
    allowed_urls: set[str] = field(default_factory=set)
    resolve: Callable[[str], list[str]] | None = None
    # Grounding: what the agent has actually seen, so its verdict can be checked.
    seen_register_names: set[str] = field(default_factory=set)
    seen_company_numbers: set[str] = field(default_factory=set)
    register_date: str | None = None
    # Role eligibility (Milestone 2b)
    anthropic_client: Any = None
    model: str | None = None
    embedder: Any = None
    soc_result: SocClassification | None = None
    eligibility_results: list[OccupationEligibility] = field(default_factory=list)
    extra_usage: list[dict[str, int]] = field(default_factory=list)


def _search_register(ctx: ToolContext, inp: SearchRegisterInput) -> dict[str, Any]:
    limit = min(max(inp.limit or 10, 1), MAX_REGISTER_RESULTS)
    with ctx.session_factory() as session:
        result = search_register(session, inp.name, town=inp.town, limit=limit)
    out = result.model_dump(mode="json")
    for c in out["candidates"]:
        ctx.seen_register_names.add(c["organisation_name"])
        c["location_count"] = len(c["locations"])
        c["locations"] = c["locations"][:MAX_LOCATIONS_PER_CANDIDATE]
    ctx.register_date = out["register_date"]
    return out


def _ch_search(ctx: ToolContext, inp: CompaniesHouseSearchInput) -> dict[str, Any]:
    result = ctx.companies_house.search(inp.query)
    ctx.seen_company_numbers.update(item.company_number for item in result.items)
    return result.model_dump(mode="json")


def _ch_profile(ctx: ToolContext, inp: CompaniesHouseProfileInput) -> dict[str, Any]:
    profile = ctx.companies_house.profile(inp.company_number)
    if profile is None:
        from sponsorlens.companies_house import normalise_company_number

        return {"found": False, "company_number": normalise_company_number(inp.company_number)}
    ctx.seen_company_numbers.add(profile.company_number)
    return {"found": True, "profile": profile.model_dump(mode="json")}


class ToolInputError(ValueError):
    pass


def _fetch(ctx: ToolContext, inp: FetchAdvertInput) -> dict[str, Any]:
    url = inp.url.strip()
    if url not in ctx.allowed_urls:
        raise ToolInputError(
            "fetch_advert may only fetch a URL the user supplied in their message."
        )
    kwargs: dict[str, Any] = {"client": ctx.http}
    if ctx.resolve is not None:
        kwargs["resolve"] = ctx.resolve
    return fetch_advert(url, **kwargs).model_dump(mode="json")


def _classify_soc(ctx: ToolContext, inp: ClassifySocInput) -> dict[str, Any]:
    if ctx.anthropic_client is None or ctx.model is None:
        raise ToolInputError("classify_soc is not available in this context.")
    with ctx.session_factory() as session:
        try:
            result = classify_soc(
                inp.job_title,
                inp.duties_text,
                session=session,
                embedder=ctx.embedder,
                client=ctx.anthropic_client,
                model=ctx.model,
            )
        except RuntimeError as exc:  # coding index not ingested
            raise ToolInputError(f"SOC classification is not available: {exc}") from exc
    ctx.soc_result = result
    ctx.extra_usage.append(result.usage)
    return result.model_dump(mode="json", exclude={"usage"})


def _check_eligibility(ctx: ToolContext, inp: CheckEligibilityInput) -> dict[str, Any]:
    with ctx.session_factory() as session:
        try:
            result = check_occupation_eligibility(
                session, inp.soc_code, salary=inp.salary, hours=inp.hours
            )
        except EligibilityDataMissing as exc:
            raise ToolInputError(f"Eligibility data is not available: {exc}") from exc
    ctx.eligibility_results.append(result)
    return result.model_dump(mode="json")


_TOOLS: dict[str, tuple[type[BaseModel], Callable[[ToolContext, Any], dict[str, Any]], str]] = {
    "search_register": (
        SearchRegisterInput,
        _search_register,
        "Fuzzy-search the UK Register of licensed sponsors (Worker and Temporary Worker) for an "
        "employer. Returns candidates grouped by organisation name with a 0-100 score "
        "(>=90 strong, 80-89 plausible, <80 weak), all register locations, routes and ratings, "
        "whether the advert town matches (town_match), and whether the trading name matched. "
        "Try the legal name, the trading name and spelling variants separately if needed.",
    ),
    "companies_house_search": (
        CompaniesHouseSearchInput,
        _ch_search,
        "Search Companies House by company name. Use it to find the legal name behind a "
        "trading/brand name, or to confirm a company exists. Results include company number, "
        "status, registered address and a snippet (which can show a former name).",
    ),
    "companies_house_profile": (
        CompaniesHouseProfileInput,
        _ch_profile,
        "Get a Companies House company profile by number: legal name, status, registered "
        "locality, SIC codes and PREVIOUS NAMES. Use it to link a renamed company to an older "
        "name that may still be on the register.",
    ),
    "fetch_advert": (
        FetchAdvertInput,
        _fetch,
        "Fetch a job advert web page, but ONLY a URL the user supplied. Obeys robots.txt. "
        "Returns page text and any structured JobPosting data (employer, title, location, "
        "salary). If status is not 'ok', tell the user the site blocked us and ask them to "
        "paste the advert text.",
    ),
    "classify_soc": (
        ClassifySocInput,
        _classify_soc,
        "Classify the role into SOC 2020 occupation codes using the ONS coding index and the "
        "duties. Returns up to 3 codes with confidence and reasons, and low_confidence=true when "
        "the classification is unreliable.",
    ),
    "check_occupation_eligibility": (
        CheckEligibilityInput,
        _check_eligibility,
        "Indicative check of a SOC 2020 code against Immigration Rules Appendix Skilled "
        "Occupations: eligible or not, which table, the going rate, and how the advertised "
        "salary compares (going rate pro-rated to the weekly hours; general threshold).",
    ),
}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": name,
        "description": description,
        "input_schema": strict_json_schema(model),
        "strict": True,
    }
    for name, (model, _fn, description) in _TOOLS.items()
]


def _error(message: str) -> tuple[str, bool]:
    return json.dumps({"error": message}), True


def run_tool(ctx: ToolContext, name: str, raw_input: Any) -> tuple[str, bool]:
    """Execute a tool call. Returns (JSON content, is_error)."""
    spec = _TOOLS.get(name)
    if spec is None:
        return _error(f"Unknown tool {name!r}")
    model, fn, _ = spec
    try:
        inp = model.model_validate(raw_input)
    except ValidationError as exc:
        fields = ", ".join(".".join(str(p) for p in e["loc"]) or "input" for e in exc.errors())
        return _error(f"Invalid input for {name}: check {fields}")
    try:
        return json.dumps(fn(ctx, inp), ensure_ascii=False), False
    except CompaniesHouseNotConfigured:
        return _error(
            "Companies House is not available (no API key configured). Continue with register "
            "evidence only and lower your confidence where Companies House would have helped."
        )
    except CompaniesHouseError as exc:
        return _error(f"Companies House is not available right now: {exc}")
    except (ToolInputError, ValueError) as exc:
        return _error(str(exc))
