"""Companies House public data API client (verified against developer-specs on 2026-11-28).

- Auth: HTTP Basic, API key as username, empty password.
- Base URL: https://api.company-information.service.gov.uk
- Rate limit: 600 requests per 5 minutes per application; over that -> HTTP 429 for the
  rest of the window (and repeated abuse can get an app banned). We stay well under it with
  a client-side sliding-window limiter and cache every response in the DB.
"""

import json
import re
import threading
import time
from collections import deque
from collections.abc import Callable

import httpx
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from sponsorlens.http import make_client
from sponsorlens.models import ApiCache

BASE_URL = "https://api.company-information.service.gov.uk"
SEARCH_TTL = 24 * 3600.0
PROFILE_TTL = 7 * 24 * 3600.0
NOT_FOUND_TTL = 24 * 3600.0
_COMPANY_NUMBER = re.compile(r"^[A-Z0-9]{8}$")


class CompaniesHouseError(RuntimeError):
    """Companies House returned an error or could not be reached."""


class CompaniesHouseNotConfigured(CompaniesHouseError):
    """No COMPANIES_HOUSE_API_KEY is set."""


class CompaniesHouseRateLimited(CompaniesHouseError):
    """HTTP 429 from Companies House."""


class CompanySummary(BaseModel):
    company_number: str
    title: str
    company_status: str | None = None
    company_type: str | None = None
    date_of_creation: str | None = None
    date_of_cessation: str | None = None
    address_snippet: str | None = None
    locality: str | None = None
    snippet: str | None = None  # CH puts extra matched text here (e.g. a former name)


class CompanySearchResult(BaseModel):
    query: str
    total_results: int | None
    items: list[CompanySummary]


class PreviousName(BaseModel):
    name: str
    effective_from: str | None = None
    ceased_on: str | None = None


class CompanyProfile(BaseModel):
    company_number: str
    company_name: str
    company_status: str | None = None
    type: str | None = None
    date_of_creation: str | None = None
    date_of_cessation: str | None = None
    locality: str | None = None
    postal_code: str | None = None
    sic_codes: list[str] = []
    previous_names: list[PreviousName] = []


def normalise_company_number(raw: str) -> str:
    """'519500' -> '00519500'; 'sc123456' -> 'SC123456'. Raises ValueError if invalid."""
    value = raw.strip().upper()
    if value.isdigit() and len(value) < 8:
        value = value.zfill(8)
    if not _COMPANY_NUMBER.match(value):
        raise ValueError(f"Not a valid Companies House company number: {raw!r}")
    return value


class RateLimiter:
    """Sliding window: at most `max_calls` per `period` seconds. Thread-safe."""

    def __init__(
        self,
        max_calls: int,
        period: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.max_calls = max_calls
        self.period = period
        self._clock = clock
        self._sleep = sleep
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            now = self._clock()
            while self._calls and now - self._calls[0] >= self.period:
                self._calls.popleft()
            if len(self._calls) >= self.max_calls:
                wait = self.period - (now - self._calls[0])
                if wait > 0:
                    self._sleep(wait)
                now = self._clock()
                self._calls.popleft()
            self._calls.append(now)


# Shared across clients in a process: the limit is per application (API key), not per object.
_DEFAULT_LIMITER = RateLimiter(max_calls=500, period=300.0)


class CompaniesHouseClient:
    def __init__(
        self,
        api_key: str | None,
        session_factory: sessionmaker[Session],
        http: httpx.Client | None = None,
        limiter: RateLimiter | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._api_key = api_key
        self._session_factory = session_factory
        self._http = http
        self._limiter = limiter or _DEFAULT_LIMITER
        self._clock = clock
        self.search_ttl = SEARCH_TTL
        self.profile_ttl = PROFILE_TTL

    # ---- cache -------------------------------------------------------------------------
    def _cache_get(self, key: str) -> tuple[int, str] | None:
        with self._session_factory() as s:
            row = s.get(ApiCache, key)
            if row is None or row.expires_at <= self._clock():
                return None
            return row.status, row.body

    def _cache_put(self, key: str, status: int, body: str, ttl: float) -> None:
        now = self._clock()
        with self._session_factory() as s:
            s.merge(
                ApiCache(key=key, status=status, body=body, fetched_at=now, expires_at=now + ttl)
            )
            try:
                s.commit()
            except IntegrityError:  # a concurrent writer stored it first; that's fine
                s.rollback()

    # ---- http --------------------------------------------------------------------------
    def _get(
        self, path: str, params: dict[str, str | int] | None, cache_key: str, ttl: float
    ) -> dict | None:
        if not self._api_key:
            raise CompaniesHouseNotConfigured("COMPANIES_HOUSE_API_KEY is not set")
        cached = self._cache_get(cache_key)
        if cached is not None:
            status, body = cached
            return None if status == 404 else json.loads(body)

        self._limiter.acquire()
        http = self._http or make_client()
        try:
            resp = http.get(
                f"{BASE_URL}{path}", params=params, auth=(self._api_key, ""), timeout=10.0
            )
        except httpx.HTTPError as exc:
            raise CompaniesHouseError(f"Companies House request failed: {exc}") from exc
        finally:
            if self._http is None:
                http.close()

        if resp.status_code == 404:
            self._cache_put(cache_key, 404, "", NOT_FOUND_TTL)
            return None
        if resp.status_code == 429:
            raise CompaniesHouseRateLimited("Companies House rate limit reached; try again later")
        if resp.status_code in (401, 403):
            raise CompaniesHouseError(
                "Companies House rejected the API key (check COMPANIES_HOUSE_API_KEY)"
            )
        if resp.status_code != 200:
            raise CompaniesHouseError(f"Companies House returned HTTP {resp.status_code}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise CompaniesHouseError("Companies House returned invalid JSON") from exc
        self._cache_put(cache_key, 200, json.dumps(data), ttl)
        return data

    # ---- endpoints ---------------------------------------------------------------------
    def search(self, query: str, items_per_page: int = 10) -> CompanySearchResult:
        q = " ".join(query.split())
        data = (
            self._get(
                "/search/companies",
                {"q": q, "items_per_page": items_per_page},
                cache_key=f"ch:search:{items_per_page}:{q.casefold()}",
                ttl=self.search_ttl,
            )
            or {}
        )
        items = []
        for it in data.get("items") or []:
            if not it.get("company_number") or not it.get("title"):
                continue
            items.append(
                CompanySummary(
                    company_number=it["company_number"],
                    title=it["title"],
                    company_status=it.get("company_status"),
                    company_type=it.get("company_type"),
                    date_of_creation=it.get("date_of_creation"),
                    date_of_cessation=it.get("date_of_cessation"),
                    address_snippet=it.get("address_snippet"),
                    locality=(it.get("address") or {}).get("locality"),
                    snippet=it.get("snippet") or None,
                )
            )
        return CompanySearchResult(query=q, total_results=data.get("total_results"), items=items)

    def profile(self, company_number: str) -> CompanyProfile | None:
        number = normalise_company_number(company_number)
        data = self._get(
            f"/company/{number}", None, cache_key=f"ch:profile:{number}", ttl=self.profile_ttl
        )
        if data is None:
            return None
        address = data.get("registered_office_address") or {}
        return CompanyProfile(
            company_number=data.get("company_number", number),
            company_name=data.get("company_name", ""),
            company_status=data.get("company_status"),
            type=data.get("type"),
            date_of_creation=data.get("date_of_creation"),
            date_of_cessation=data.get("date_of_cessation"),
            locality=address.get("locality"),
            postal_code=address.get("postal_code"),
            sic_codes=data.get("sic_codes") or [],
            previous_names=[
                PreviousName(**{k: p.get(k) for k in ("name", "effective_from", "ceased_on")})
                for p in data.get("previous_company_names") or []
                if p.get("name")
            ],
        )
