import json
from datetime import UTC, date, datetime

import httpx
import pytest
import respx

from sponsorlens.agent.tools import TOOL_DEFINITIONS, ToolContext, run_tool
from sponsorlens.companies_house import BASE_URL, CompaniesHouseClient
from sponsorlens.register.ingest import ingest_file
from sponsorlens.search import clear_index_cache

FETCHED = datetime(2026, 11, 28, tzinfo=UTC)


@pytest.fixture
def ctx(session_factory, sample_csv):
    clear_index_cache()
    with session_factory() as s:
        ingest_file(
            s, sample_csv, source_url="x", register_date=date(2026, 11, 27), fetched_at=FETCHED
        )
    http = httpx.Client()
    ch = CompaniesHouseClient(api_key="k", session_factory=session_factory, http=http)
    yield ToolContext(
        session_factory=session_factory,
        companies_house=ch,
        http=http,
        allowed_urls={"https://jobs.example.com/job/1"},
        resolve=lambda host: ["93.184.216.34"],
    )
    http.close()
    clear_index_cache()


def call(ctx, tool, **inp):
    content, is_error = run_tool(ctx, tool, inp)
    return json.loads(content), is_error


def test_definitions_are_strict_and_named():
    names = {t["name"] for t in TOOL_DEFINITIONS}
    assert names == {
        "search_register",
        "companies_house_search",
        "companies_house_profile",
        "fetch_advert",
    }
    for t in TOOL_DEFINITIONS:
        assert t["strict"] is True
        assert t["description"]
        schema = t["input_schema"]
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])


def test_search_register_tool(ctx):
    out, err = call(
        ctx, "search_register", name="Tesco Stores Ltd", town="Welwyn Garden City", limit=None
    )
    assert not err
    top = out["candidates"][0]
    assert top["organisation_name"] == "Tesco Stores Limited"
    assert top["town_match"] is True
    assert out["register_date"] == "2026-11-27"
    assert "Tesco Stores Limited" in ctx.seen_register_names


def test_search_register_caps_limit(ctx):
    out, err = call(ctx, "search_register", name="Ltd", town=None, limit=500)
    assert not err
    assert len(out["candidates"]) <= 20


def test_search_register_trims_long_location_lists(ctx):
    out, _ = call(ctx, "search_register", name="Anglo Beef Processors", town=None, limit=1)
    c = out["candidates"][0]
    assert c["location_count"] == 8
    assert len(c["locations"]) <= 8


def test_invalid_input_is_an_error_result(ctx):
    out, err = call(ctx, "search_register", town=None, limit=None)  # name missing
    assert err
    assert "name" in out["error"]


def test_unknown_tool(ctx):
    out, err = call(ctx, "delete_everything")
    assert err


@respx.mock
def test_companies_house_tools(ctx):
    respx.get(f"{BASE_URL}/search/companies").respond(
        json={
            "items": [
                {
                    "title": "TESCO STORES LIMITED",
                    "company_number": "00519500",
                    "company_status": "active",
                }
            ],
            "total_results": 1,
        }
    )
    respx.get(f"{BASE_URL}/company/00519500").respond(
        json={
            "company_name": "TESCO STORES LIMITED",
            "company_number": "00519500",
            "company_status": "active",
            "registered_office_address": {"locality": "Welwyn Garden City"},
            "previous_company_names": [{"name": "OLD TESCO LIMITED"}],
        }
    )

    out, err = call(ctx, "companies_house_search", query="Tesco Stores")
    assert not err and out["items"][0]["company_number"] == "00519500"

    out, err = call(ctx, "companies_house_profile", company_number="519500")
    assert not err
    assert out["found"] is True
    assert out["profile"]["previous_names"][0]["name"] == "OLD TESCO LIMITED"
    assert "00519500" in ctx.seen_company_numbers


@respx.mock
def test_companies_house_profile_not_found(ctx):
    respx.get(f"{BASE_URL}/company/00000001").respond(status_code=404)
    out, err = call(ctx, "companies_house_profile", company_number="00000001")
    assert not err and out == {"found": False, "company_number": "00000001"}


def test_companies_house_bad_number_is_error(ctx):
    out, err = call(ctx, "companies_house_profile", company_number="../../etc")
    assert err


def test_companies_house_unconfigured_degrades_gracefully(ctx, session_factory):
    ctx.companies_house = CompaniesHouseClient(api_key=None, session_factory=session_factory)
    out, err = call(ctx, "companies_house_search", query="Tesco")
    assert err
    assert "not available" in out["error"].lower()


@respx.mock
def test_fetch_advert_only_for_user_supplied_urls(ctx):
    respx.get("https://jobs.example.com/robots.txt").respond(status_code=404)
    respx.get("https://jobs.example.com/job/1").respond(
        html="<h1>Data Analyst</h1><p>Acme Ltd, Leeds</p>"
    )

    out, err = call(ctx, "fetch_advert", url="https://jobs.example.com/job/1")
    assert not err and out["status"] == "ok"
    assert "Acme Ltd" in out["text"]

    out, err = call(ctx, "fetch_advert", url="https://elsewhere.example.com/x")
    assert err
    assert "user" in out["error"].lower()
