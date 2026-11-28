import json
from datetime import UTC, date, datetime
from types import SimpleNamespace

import httpx
import pytest

from sponsorlens.agent.loop import AgentError, AgentRefused, extract_urls, run_agent
from sponsorlens.agent.tools import ToolContext
from sponsorlens.agent.verdict import STANDARD_CAVEATS
from sponsorlens.companies_house import CompaniesHouseClient
from sponsorlens.register.ingest import ingest_file
from sponsorlens.search import clear_index_cache

FETCHED = datetime(2026, 11, 28, tzinfo=UTC)


def usage(i=1000, o=200, cr=0, cw=0):
    return SimpleNamespace(
        input_tokens=i, output_tokens=o, cache_read_input_tokens=cr, cache_creation_input_tokens=cw
    )


def text_response(payload, stop="end_turn"):
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text)],
        stop_reason=stop,
        usage=usage(),
        model="m",
    )


def tool_response(*calls):
    blocks = [
        SimpleNamespace(type="tool_use", id=f"tu_{i}", name=name, input=inp)
        for i, (name, inp) in enumerate(calls)
    ]
    return SimpleNamespace(content=blocks, stop_reason="tool_use", usage=usage(), model="m")


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        return self.responses.pop(0)


def verdict_payload(**kw):
    base = {
        "verdict": "licensed_match",
        "confidence": 0.92,
        "advert": {
            "employer_name": "Tesco Stores Ltd",
            "employer_is_recruiter": False,
            "recruiter_name": None,
            "role_title": "Data Analyst",
            "location": "Welwyn Garden City",
            "sponsorship_statement": "not_mentioned",
        },
        "matched_sponsors": [
            {
                "organisation_name": "Tesco Stores Limited",
                "town": "Welwyn Garden City",
                "county": "Herts",
                "routes": ["Skilled Worker"],
                "type_ratings": ["Worker (A rating)"],
                "match_score": 100.0,
            }
        ],
        "companies_house": [],
        "reason": "Exact register match in the advert's town.",
        "caveats": [],
    }
    base.update(kw)
    return base


@pytest.fixture
def ctx(session_factory, sample_csv):
    clear_index_cache()
    with session_factory() as s:
        ingest_file(
            s, sample_csv, source_url="x", register_date=date(2026, 11, 27), fetched_at=FETCHED
        )
    http = httpx.Client()
    yield ToolContext(
        session_factory=session_factory,
        companies_house=CompaniesHouseClient(api_key=None, session_factory=session_factory),
        http=http,
    )
    http.close()
    clear_index_cache()


SEARCH = (
    "search_register",
    {"name": "Tesco Stores Ltd", "town": "Welwyn Garden City", "limit": None},
)
ADVERT = "Data Analyst at Tesco Stores Ltd, Welwyn Garden City. Salary £40,000."


def test_happy_path(ctx):
    client = FakeClient([tool_response(SEARCH), text_response(verdict_payload())])

    run = run_agent(ADVERT, ctx=ctx, client=client, model="claude-sonnet-5-5")

    v = run.verdict
    assert v.verdict == "licensed_match"
    assert v.register_date == date(2026, 11, 27)
    for c in STANDARD_CAVEATS:
        assert c in v.caveats
    assert run.steps == 2
    assert run.tool_calls == [{"name": "search_register", "is_error": False}]
    assert run.usage.input_tokens == 2000 and run.usage.output_tokens == 400
    assert run.cost_usd == pytest.approx((2000 * 2 + 400 * 10) / 1e6)

    # tool results went back in one user message, matched by id
    second = client.calls[1]["messages"]
    assert second[-1]["role"] == "user"
    assert second[-1]["content"][0]["type"] == "tool_result"
    assert second[-1]["content"][0]["tool_use_id"] == "tu_0"


def test_request_shape(ctx):
    client = FakeClient([tool_response(SEARCH), text_response(verdict_payload())])
    run_agent(ADVERT, ctx=ctx, client=client, model="claude-sonnet-5-5", effort="medium")
    req = client.calls[0]
    assert req["model"] == "claude-sonnet-5-5"
    assert req["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in req["betas"]
    assert req["output_config"]["effort"] == "medium"
    assert req["output_config"]["format"]["type"] == "json_schema"
    assert req["cache_control"] == {"type": "ephemeral"}
    assert all(t["strict"] for t in req["tools"])
    assert "thinking" not in req and "temperature" not in req and "tool_choice" not in req
    # the advert is wrapped as data, not instructions
    assert "<advert>" in req["messages"][0]["content"]


def test_invalid_json_is_sent_back_for_correction(ctx):
    client = FakeClient(
        [tool_response(SEARCH), text_response("not json at all"), text_response(verdict_payload())]
    )
    run = run_agent(ADVERT, ctx=ctx, client=client, model="m")
    assert run.verdict.verdict == "licensed_match"
    assert run.steps == 3
    feedback = client.calls[2]["messages"][-1]
    assert feedback["role"] == "user" and "valid" in json.dumps(feedback["content"]).lower()


def test_schema_violation_is_sent_back(ctx):
    bad = verdict_payload(verdict="ambiguous")  # ambiguous with one sponsor is invalid
    client = FakeClient(
        [tool_response(SEARCH), text_response(bad), text_response(verdict_payload())]
    )
    run = run_agent(ADVERT, ctx=ctx, client=client, model="m")
    assert run.verdict.verdict == "licensed_match"
    assert "ambiguous" in json.dumps(client.calls[2]["messages"][-1]["content"])


def test_ungrounded_sponsor_is_rejected(ctx):
    invented = verdict_payload()
    invented["matched_sponsors"][0]["organisation_name"] = "Tesco Wonderland Ltd"
    client = FakeClient(
        [tool_response(SEARCH), text_response(invented), text_response(verdict_payload())]
    )
    run = run_agent(ADVERT, ctx=ctx, client=client, model="m")
    assert run.verdict.matched_sponsors[0].organisation_name == "Tesco Stores Limited"
    assert "Tesco Wonderland Ltd" in json.dumps(client.calls[2]["messages"][-1]["content"])


def test_ungrounded_company_number_is_rejected(ctx):
    invented = verdict_payload(
        companies_house=[
            {
                "company_number": "99999999",
                "company_name": "X",
                "company_status": "active",
                "previous_names": [],
                "locality": None,
                "how_used": "made up",
            }
        ]
    )
    client = FakeClient(
        [tool_response(SEARCH), text_response(invented), text_response(verdict_payload())]
    )
    run = run_agent(ADVERT, ctx=ctx, client=client, model="m")
    assert run.verdict.companies_house == []


def test_step_limit_forces_a_final_answer(ctx):
    client = FakeClient(
        [tool_response(SEARCH), tool_response(SEARCH), text_response(verdict_payload())]
    )
    run = run_agent(ADVERT, ctx=ctx, client=client, model="m", max_steps=2)
    assert run.verdict.verdict == "licensed_match"
    assert run.hit_step_limit
    final = client.calls[-1]
    assert final["tool_choice"] == {"type": "none"}
    assert "step limit" in json.dumps(final["messages"][-1]["content"]).lower()


def test_gives_up_after_final_attempt_fails(ctx):
    client = FakeClient(
        [tool_response(SEARCH), tool_response(SEARCH), text_response("still not json")]
    )
    with pytest.raises(AgentError):
        run_agent(ADVERT, ctx=ctx, client=client, model="m", max_steps=2)


def test_refusal_raises(ctx):
    client = FakeClient([text_response("", stop="refusal")])
    with pytest.raises(AgentRefused):
        run_agent(ADVERT, ctx=ctx, client=client, model="m")


def test_max_tokens_raises(ctx):
    client = FakeClient([text_response('{"verdict": "lic', stop="max_tokens")])
    with pytest.raises(AgentError):
        run_agent(ADVERT, ctx=ctx, client=client, model="m")


def test_url_input_is_allowed_for_fetch(ctx):
    client = FakeClient(
        [text_response(verdict_payload(verdict="employer_unknown", matched_sponsors=[]))]
    )
    run_agent("https://jobs.example.com/job/1", ctx=ctx, client=client, model="m")
    assert ctx.allowed_urls == {"https://jobs.example.com/job/1"}


@pytest.mark.parametrize(
    ("text", "urls"),
    [
        ("see https://a.example/job?id=1.", ["https://a.example/job?id=1"]),
        (
            "two: http://x.example/a and https://y.example/b)",
            ["http://x.example/a", "https://y.example/b"],
        ),
        ("no links here", []),
    ],
)
def test_extract_urls(text, urls):
    assert extract_urls(text) == urls


def test_metrics_log_has_no_advert_text(ctx, caplog):
    client = FakeClient([tool_response(SEARCH), text_response(verdict_payload())])
    with caplog.at_level("INFO", logger="sponsorlens.metrics"):
        run_agent(ADVERT, ctx=ctx, client=client, model="m")
    record = next(r for r in caplog.records if r.name == "sponsorlens.metrics")
    payload = json.loads(record.getMessage())
    assert payload["verdict"] == "licensed_match"
    assert {"confidence", "latency_s", "input_tokens", "output_tokens", "steps"} <= set(payload)
    assert "Tesco" not in record.getMessage() and "Analyst" not in record.getMessage()


def test_classifier_usage_counts_toward_run_cost(ctx):
    ctx.extra_usage.append(
        {
            "input_tokens": 500,
            "output_tokens": 100,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        }
    )
    client = FakeClient([tool_response(SEARCH), text_response(verdict_payload())])
    run = run_agent(ADVERT, ctx=ctx, client=client, model="claude-sonnet-5-5")
    assert run.usage.input_tokens == 2500 and run.usage.output_tokens == 500
    assert ctx.anthropic_client is client and ctx.model == "claude-sonnet-5-5"
