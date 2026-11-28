import html
import logging
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from sponsorlens.agent.loop import AgentError, AgentRun, Usage
from sponsorlens.agent.verdict import Verdict, VerdictDraft
from sponsorlens.config import Settings
from sponsorlens.register.ingest import ingest_file
from sponsorlens.search import clear_index_cache
from sponsorlens.web.app import create_app
from sponsorlens.web.ratelimit import CheckLimiter
from tests.agent.test_loop import verdict_payload

HX = {"HX-Request": "true"}
ADVERT = (
    "Data Analyst at Tesco Stores Ltd, Welwyn Garden City. GBP 40,000. Secret-advert-marker-123."
)


def make_run(**kw) -> AgentRun:
    v = Verdict.from_draft(
        VerdictDraft.model_validate(verdict_payload(**kw)), register_date=date(2026, 11, 27)
    )
    return AgentRun(
        verdict=v,
        steps=2,
        hit_step_limit=False,
        tool_calls=[],
        usage=Usage(),
        cost_usd=0.01,
        latency_s=3.2,
        model="m",
    )


class FakeAgent:
    def __init__(self, result=None, error=None):
        self.inputs = []
        self.result = result or make_run()
        self.error = error

    def __call__(self, advert):
        self.inputs.append(advert)
        if self.error:
            raise self.error
        return self.result


@pytest.fixture
def sf(session_factory, sample_csv):
    clear_index_cache()
    with session_factory() as s:
        ingest_file(
            s,
            sample_csv,
            source_url="x",
            register_date=date(2026, 11, 27),
            fetched_at=datetime(2026, 11, 28, tzinfo=UTC),
        )
    yield session_factory
    clear_index_cache()


def client_for(sf, runner, limiter=None):
    settings = Settings(_env_file=None)
    app = create_app(
        settings=settings,
        session_factory=sf,
        runner=runner,
        limiter=limiter
        or CheckLimiter(per_minute=100, per_day=100, global_per_day=100, max_concurrent=4),
    )
    return TestClient(app)


def test_index_renders_with_register_info_and_disclaimer(sf):
    r = client_for(sf, FakeAgent()).get("/")
    assert r.status_code == 200
    assert "Does this employer hold a UK sponsor licence?" in r.text
    assert "27 November 2026" in r.text and "42 licences" in r.text
    assert "Not legal or immigration advice" in r.text
    assert 'hx-post="/check"' in r.text and 'method="post"' in r.text
    assert "Basic mode" not in r.text


def test_security_headers(sf):
    r = client_for(sf, FakeAgent()).get("/")
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"


def test_htmx_check_returns_verdict_card(sf):
    agent = FakeAgent()
    r = client_for(sf, agent).post("/check", data={"advert": ADVERT}, headers=HX)
    assert r.status_code == 200
    assert "<html" not in r.text  # partial only
    assert "Licensed sponsor found" in r.text
    assert "Tesco Stores Limited" in r.text and "Welwyn Garden City" in r.text
    assert "Confidence 92%" in r.text
    assert "does not mean the employer is sponsoring this particular role" in r.text
    assert agent.inputs == [ADVERT]


def test_plain_form_post_returns_full_page(sf):
    r = client_for(sf, FakeAgent()).post("/check", data={"advert": ADVERT})
    assert r.status_code == 200
    assert "<html" in r.text and "Licensed sponsor found" in r.text


def test_url_is_passed_to_the_agent(sf):
    agent = FakeAgent()
    client_for(sf, agent).post("/check", data={"url": "https://jobs.example.com/1"}, headers=HX)
    assert agent.inputs == ["https://jobs.example.com/1"]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"advert": "  ", "url": ""}, "Paste the advert text"),
        ({"url": "ftp://x.example/1"}, "doesn't look like a web address"),
        ({"url": "javascript:alert(1)"}, "doesn't look like a web address"),
        ({"advert": "x" * 20_001}, "too long"),
    ],
)
def test_input_validation(sf, data, message):
    agent = FakeAgent()
    r = client_for(sf, agent).post("/check", data=data, headers=HX)
    assert r.status_code == 400
    assert message in html.unescape(r.text)
    assert agent.inputs == []


def test_rate_limit_returns_429_with_retry_after(sf):
    limiter = CheckLimiter(per_minute=1, per_day=10, global_per_day=10, max_concurrent=4)
    c = client_for(sf, FakeAgent(), limiter=limiter)
    assert c.post("/check", data={"advert": ADVERT}, headers=HX).status_code == 200
    r = c.post("/check", data={"advert": ADVERT}, headers=HX)
    assert r.status_code == 429
    assert int(r.headers["retry-after"]) > 0
    assert "wait a minute" in r.text


def test_agent_failure_is_friendly_and_does_not_leak(sf, caplog):
    c = client_for(sf, FakeAgent(error=AgentError("internal detail xyz")))
    r = c.post("/check", data={"advert": ADVERT}, headers=HX)
    assert r.status_code == 502
    assert "couldn't reach a reliable answer" in html.unescape(r.text)
    assert "internal detail xyz" not in r.text


def test_unexpected_error_returns_503(sf):
    c = client_for(sf, FakeAgent(error=RuntimeError("api down")))
    r = c.post("/check", data={"advert": ADVERT}, headers=HX)
    assert r.status_code == 503 and "unavailable" in r.text


def test_advert_text_is_never_logged(sf, caplog):
    with caplog.at_level(logging.DEBUG):
        client_for(sf, FakeAgent(error=RuntimeError("boom"))).post(
            "/check", data={"advert": ADVERT}, headers=HX
        )
        client_for(sf, FakeAgent()).post("/check", data={"advert": ADVERT}, headers=HX)
    assert "Secret-advert-marker-123" not in caplog.text


def test_basic_mode_without_agent(sf):
    c = client_for(sf, None)
    page = c.get("/")
    assert "Basic mode" in page.text
    r = c.post(
        "/check",
        data={"advert": "Data Analyst - Tesco Stores Ltd, Welwyn Garden City."},
        headers=HX,
    )
    assert r.status_code == 200
    assert "Basic name match, not the AI check" in r.text
    assert "Tesco Stores Limited" in r.text
    url_only = c.post("/check", data={"url": "https://jobs.example.com/1"}, headers=HX)
    assert url_only.status_code == 400 and "paste the advert text" in url_only.text.lower()


def test_role_eligibility_section_renders(sf):
    from tests.agent.test_verdict import _elig, _soc

    run = make_run()
    run.verdict = Verdict.from_draft(
        VerdictDraft.model_validate(verdict_payload()),
        register_date=date(2026, 11, 27),
        soc=_soc(),
        eligibility=[_elig()],
    )
    r = client_for(sf, FakeAgent(result=run)).post("/check", data={"advert": ADVERT}, headers=HX)
    assert "SOC 2131" in r.text
    assert "Listed as eligible" in r.text
    assert "meets both" in r.text
    assert "indicative only" in r.text.lower()


def test_changes_page(sf, sample_csv, tmp_path):
    lines = (
        sample_csv.read_text(encoding="utf-8").rstrip("\r\n")
        + "\nBrand New Widgets Ltd,Leeds,,Worker (A rating),Skilled Worker\n"
    )
    day2 = tmp_path / "d2.csv"
    day2.write_text(lines, encoding="utf-8")
    with sf() as s:
        ingest_file(
            s,
            day2,
            source_url="x",
            register_date=date(2026, 11, 28),
            fetched_at=datetime(2026, 11, 28, tzinfo=UTC),
        )
    r = client_for(sf, FakeAgent()).get("/changes")
    assert r.status_code == 200
    assert "28 November 2026" in r.text and "Brand New Widgets Ltd" in r.text
    assert "First snapshot we loaded" in r.text


def test_about_and_health(sf):
    c = client_for(sf, FakeAgent())
    assert "Privacy" in c.get("/about").text
    h = c.get("/healthz").json()
    assert h == {
        "status": "ok",
        "version": h["version"],
        "register_date": "2026-11-27",
        "agent_available": True,
    }


def test_proxy_header_only_trusted_when_enabled(sf):
    limiter = CheckLimiter(per_minute=1, per_day=10, global_per_day=10, max_concurrent=4)
    c = client_for(sf, FakeAgent(), limiter=limiter)
    c.post("/check", data={"advert": ADVERT}, headers={**HX, "X-Forwarded-For": "1.1.1.1"})
    # forwarded header ignored by default: same client, so the second request is limited
    r = c.post("/check", data={"advert": ADVERT}, headers={**HX, "X-Forwarded-For": "2.2.2.2"})
    assert r.status_code == 429


def test_head_and_favicon(sf):
    c = client_for(sf, FakeAgent())
    assert c.head("/").status_code == 200
    assert c.get("/static/favicon.svg").status_code == 200


def test_auto_runner_is_off_without_a_real_anthropic_key(sf):
    from sponsorlens.web.app import build_agent_runner

    assert build_agent_runner(Settings(_env_file=None, anthropic_api_key=""), sf) is None
    assert (
        build_agent_runner(Settings(_env_file=None, anthropic_api_key="AIzaWrongProvider"), sf)
        is None
    )
