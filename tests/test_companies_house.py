import base64

import httpx
import pytest
import respx

from sponsorlens.companies_house import (
    BASE_URL,
    CompaniesHouseClient,
    CompaniesHouseError,
    CompaniesHouseNotConfigured,
    CompaniesHouseRateLimited,
    RateLimiter,
    normalise_company_number,
)

SEARCH_JSON = {
    "items": [
        {
            "title": "TESCO STORES LIMITED",
            "company_number": "00519500",
            "company_status": "active",
            "company_type": "ltd",
            "date_of_creation": "1953-06-30",
            "address_snippet": "Tesco House, Shire Park, Kestrel Way, Welwyn Garden City, AL7 1GA",
            "address": {"locality": "Welwyn Garden City", "postal_code": "AL7 1GA"},
            "snippet": "",
            "kind": "searchresults#company",
            "links": {"self": "/company/00519500"},
        }
    ],
    "items_per_page": 10,
    "kind": "search#companies",
    "start_index": 0,
    "total_results": 1,
}

PROFILE_JSON = {
    "company_name": "TESCO STORES LIMITED",
    "company_number": "00519500",
    "company_status": "active",
    "type": "ltd",
    "date_of_creation": "1953-06-30",
    "registered_office_address": {
        "address_line_1": "Tesco House",
        "locality": "Welwyn Garden City",
        "postal_code": "AL7 1GA",
    },
    "sic_codes": ["47110"],
    "previous_company_names": [
        {
            "name": "TESCO STORES (HOLDINGS) LIMITED",
            "effective_from": "1953-06-30",
            "ceased_on": "1983-01-01",
        }
    ],
    "links": {"self": "/company/00519500"},
}


class FakeClock:
    def __init__(self):
        self.now = 1000.0
        self.slept = 0.0

    def time(self):
        return self.now

    def sleep(self, s):
        self.slept += s
        self.now += s


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def ch(session_factory, clock):
    http = httpx.Client()
    client = CompaniesHouseClient(
        api_key="test-key",
        session_factory=session_factory,
        http=http,
        limiter=RateLimiter(max_calls=3, period=10.0, clock=clock.time, sleep=clock.sleep),
        clock=clock.time,
    )
    yield client
    http.close()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("519500", "00519500"),
        (" 00519500 ", "00519500"),
        ("sc123456", "SC123456"),
        ("OC301234", "OC301234"),
    ],
)
def test_normalise_company_number(raw, expected):
    assert normalise_company_number(raw) == expected


@pytest.mark.parametrize("raw", ["", "123456789", "AB12", "00519500; DROP", "../company/1"])
def test_bad_company_numbers_rejected(raw):
    with pytest.raises(ValueError):
        normalise_company_number(raw)


@respx.mock
def test_search_uses_basic_auth_and_parses(ch):
    route = respx.get(f"{BASE_URL}/search/companies").respond(json=SEARCH_JSON)

    result = ch.search("Tesco Stores")

    req = route.calls.last.request
    assert req.url.params["q"] == "Tesco Stores"
    assert req.headers["authorization"] == "Basic " + base64.b64encode(b"test-key:").decode()
    item = result.items[0]
    assert (item.company_number, item.title, item.locality) == (
        "00519500",
        "TESCO STORES LIMITED",
        "Welwyn Garden City",
    )
    assert result.total_results == 1


@respx.mock
def test_profile_includes_previous_names(ch):
    respx.get(f"{BASE_URL}/company/00519500").respond(json=PROFILE_JSON)

    p = ch.profile("519500")

    assert p.company_name == "TESCO STORES LIMITED"
    assert p.locality == "Welwyn Garden City"
    assert [n.name for n in p.previous_names] == ["TESCO STORES (HOLDINGS) LIMITED"]
    assert p.sic_codes == ["47110"]


@respx.mock
def test_profile_not_found_returns_none_and_is_cached(ch):
    route = respx.get(f"{BASE_URL}/company/00000001").respond(status_code=404, json={"errors": []})

    assert ch.profile("00000001") is None
    assert ch.profile("00000001") is None
    assert route.call_count == 1


@respx.mock
def test_responses_are_cached_until_ttl(ch, clock):
    route = respx.get(f"{BASE_URL}/search/companies").respond(json=SEARCH_JSON)

    ch.search("Tesco Stores")
    ch.search("  tesco   STORES ")  # same normalised query
    assert route.call_count == 1

    clock.now += ch.search_ttl + 1
    ch.search("Tesco Stores")
    assert route.call_count == 2


@respx.mock
def test_cache_survives_new_client(ch, session_factory, clock):
    route = respx.get(f"{BASE_URL}/company/00519500").respond(json=PROFILE_JSON)
    ch.profile("00519500")

    with httpx.Client() as http:
        fresh = CompaniesHouseClient(
            api_key="test-key", session_factory=session_factory, http=http, clock=clock.time
        )
        assert fresh.profile("00519500").company_name == "TESCO STORES LIMITED"
    assert route.call_count == 1


@respx.mock
def test_429_raises_rate_limited_and_is_not_cached(ch):
    route = respx.get(f"{BASE_URL}/search/companies").respond(status_code=429)
    with pytest.raises(CompaniesHouseRateLimited):
        ch.search("Tesco")
    with pytest.raises(CompaniesHouseRateLimited):
        ch.search("Tesco")
    assert route.call_count == 2


@respx.mock
def test_server_error_raises(ch):
    respx.get(f"{BASE_URL}/search/companies").respond(status_code=502)
    with pytest.raises(CompaniesHouseError):
        ch.search("Tesco")


@respx.mock
def test_401_raises_clear_error(ch):
    respx.get(f"{BASE_URL}/search/companies").respond(status_code=401)
    with pytest.raises(CompaniesHouseError, match="key"):
        ch.search("Tesco")


def test_missing_key_raises_not_configured(session_factory):
    client = CompaniesHouseClient(api_key=None, session_factory=session_factory)
    with pytest.raises(CompaniesHouseNotConfigured):
        client.search("Tesco")


def test_rate_limiter_waits_when_window_full(clock):
    limiter = RateLimiter(max_calls=3, period=10.0, clock=clock.time, sleep=clock.sleep)
    for _ in range(3):
        limiter.acquire()
    assert clock.slept == 0
    limiter.acquire()
    assert clock.slept == pytest.approx(10.0)


@respx.mock
def test_cached_calls_do_not_consume_rate_limit(ch, clock):
    respx.get(f"{BASE_URL}/search/companies").respond(json=SEARCH_JSON)
    for _ in range(10):
        ch.search("Tesco Stores")
    assert clock.slept == 0
