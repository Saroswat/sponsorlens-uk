"""Agent tools: typed inputs, strict JSON-schema definitions, and a dispatcher that always
returns JSON (errors included) so the model can recover instead of the loop crashing."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session, sessionmaker

from sponsorlens.agent.verdict import strict_json_schema
from sponsorlens.companies_house import (
    CompaniesHouseClient,
    CompaniesHouseError,
    CompaniesHouseNotConfigured,
)
from sponsorlens.fetch_advert import fetch_advert
from sponsorlens.search import search_register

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
