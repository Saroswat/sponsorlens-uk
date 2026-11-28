"""SponsorLens UK web app: FastAPI + Jinja2 + HTMX. No login, no stored adverts."""

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session, sessionmaker

from sponsorlens import __version__
from sponsorlens.agent.loop import AgentError, AgentRefused, AgentRun
from sponsorlens.agent.verdict import STANDARD_CAVEATS
from sponsorlens.config import Settings, get_settings
from sponsorlens.evaluation.baseline import baseline_predict
from sponsorlens.register.changes import recent_changes
from sponsorlens.register.ingest import latest_snapshot
from sponsorlens.web.ratelimit import CheckLimiter, LimitExceeded

log = logging.getLogger(__name__)
HERE = Path(__file__).parent
REGISTER_URL = "https://www.gov.uk/government/publications/register-of-licensed-sponsors-workers"

Runner = Callable[[str], AgentRun]

VERDICT_LABELS = {
    "licensed_match": ("Licensed sponsor found", "good"),
    "likely_match": ("Probably a licensed sponsor", "good"),
    "ambiguous": ("Several possible sponsors", "warn"),
    "not_found": ("No licensed sponsor found", "bad"),
    "advert_excludes_sponsorship": ("The advert says no sponsorship", "warn"),
    "employer_unknown": ("Employer not identified", "neutral"),
}
LIMIT_MESSAGES = {
    "minute": "You're checking adverts quickly. Please wait a minute and try again.",
    "day": "You've reached today's limit of checks. Please try again tomorrow.",
    "global": "SponsorLens has reached its daily limit of checks. Please try again tomorrow.",
    "busy": "SponsorLens is busy right now. Please try again in a few seconds.",
}
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'; "
        "object-src 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def build_agent_runner(settings: Settings, session_factory: sessionmaker[Session]) -> Runner | None:
    """Real agent runner, or None when no Anthropic API key is configured."""
    if not settings.anthropic_key:
        return None
    from sponsorlens.agent.loop import run_agent
    from sponsorlens.agent.tools import ToolContext
    from sponsorlens.cli import make_anthropic_client
    from sponsorlens.companies_house import CompaniesHouseClient
    from sponsorlens.http import make_client
    from sponsorlens.soc.embeddings import FastEmbedder

    client = make_anthropic_client(settings)
    http = make_client()
    embedder = FastEmbedder(cache_dir=settings.data_dir / "models")
    ch_key = settings.companies_house_key

    def run(advert: str) -> AgentRun:
        ctx = ToolContext(
            session_factory=session_factory,
            companies_house=CompaniesHouseClient(ch_key, session_factory, http=http),
            http=http,
            embedder=embedder,
        )
        return run_agent(
            advert,
            ctx=ctx,
            client=client,
            model=settings.anthropic_model,
            effort=settings.anthropic_effort,
            max_steps=settings.agent_max_steps,
        )

    return run


def create_app(
    *,
    settings: Settings | None = None,
    session_factory: sessionmaker[Session] | None = None,
    runner: Runner | None | str = "auto",
    limiter: CheckLimiter | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    if session_factory is None:
        from sponsorlens.db import ensure_schema, make_engine, make_session_factory

        engine = make_engine(settings.database_url)
        ensure_schema(engine)
        session_factory = make_session_factory(engine)
    agent: Runner | None = (
        build_agent_runner(settings, session_factory) if runner == "auto" else runner
    )  # type: ignore[assignment]
    limiter = limiter or CheckLimiter(
        per_minute=settings.rate_limit_per_minute,
        per_day=settings.rate_limit_per_day,
        global_per_day=settings.global_checks_per_day,
        max_concurrent=settings.max_concurrent_checks,
    )

    app = FastAPI(
        title="SponsorLens UK", version=__version__, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(
        VERDICT_LABELS=VERDICT_LABELS, REGISTER_URL=REGISTER_URL, STANDARD_CAVEATS=STANDARD_CAVEATS
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        return response

    def register_info() -> dict[str, Any]:
        with session_factory() as session:
            snap = latest_snapshot(session)
        return {
            "register_date": snap.register_date if snap else None,
            "licence_count": snap.licence_count if snap else None,
        }

    def page(request: Request, name: str, status: int = 200, **ctx: Any) -> HTMLResponse:
        base = {
            "agent_available": agent is not None,
            "max_chars": settings.max_advert_chars,
            **register_info(),
        }
        return templates.TemplateResponse(request, name, {**base, **ctx}, status_code=status)

    def result(request: Request, partial: str, status: int = 200, **ctx: Any) -> HTMLResponse:
        if request.headers.get("HX-Request") == "true":
            return page(request, partial, status, **ctx)
        return page(request, "index.html", status, result_template=partial, **ctx)

    def client_id(request: Request) -> str:
        if settings.trust_proxy_headers:
            forwarded = request.headers.get("X-Forwarded-For", "")
            if forwarded:
                return forwarded.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    @app.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        return page(request, "index.html")

    @app.post("/check", response_class=HTMLResponse)
    def check(request: Request, advert: str = Form(""), url: str = Form("")) -> Response:
        text, link = advert.strip(), url.strip()
        if not text and not link:
            return result(
                request,
                "_error.html",
                400,
                message="Paste the advert text or enter its web address.",
            )
        if len(text) > settings.max_advert_chars:
            return result(
                request,
                "_error.html",
                400,
                message=f"That advert is too long. Please paste at most {settings.max_advert_chars:,} characters.",
            )
        if link:
            parts = urlparse(link)
            if parts.scheme not in ("http", "https") or not parts.hostname or len(link) > 2000:
                return result(
                    request,
                    "_error.html",
                    400,
                    message="That doesn't look like a web address (it should start with https://).",
                )
        if agent is None and not text:
            return result(
                request,
                "_error.html",
                400,
                message="Reading adverts from a web address needs the AI checker, which isn't switched on here. Please paste the advert text instead.",
            )

        try:
            slot = limiter.acquire(client_id(request))
        except LimitExceeded as exc:
            response = result(
                request,
                "_error.html",
                429 if exc.scope != "busy" else 503,
                message=LIMIT_MESSAGES[exc.scope],
            )
            response.headers["Retry-After"] = str(exc.retry_after)
            return response

        with slot:
            if agent is None:
                with session_factory() as session:
                    basic = baseline_predict(session, text)
                return result(request, "_basic_verdict.html", basic=basic)
            agent_input = f"{link}\n\n{text}".strip() if link else text
            try:
                run = agent(agent_input)
            except AgentRefused:
                return result(
                    request,
                    "_error.html",
                    422,
                    message="We couldn't assess this text. Please check it's a job advert and try again.",
                )
            except AgentError:
                log.warning("Agent failed to produce a verdict")
                return result(
                    request,
                    "_error.html",
                    502,
                    message="We couldn't reach a reliable answer for this advert. Please try again, or paste the text if you used a link.",
                )
            except (
                Exception
            ) as exc:  # API outages, network errors: never leak details or the advert
                log.error("Check failed: %s", type(exc).__name__)
                return result(
                    request,
                    "_error.html",
                    503,
                    message="The checker is unavailable right now. Please try again later.",
                )
        return result(request, "_verdict.html", run=run, v=run.verdict)

    @app.get("/changes", response_class=HTMLResponse)
    def changes(request: Request) -> HTMLResponse:
        with session_factory() as session:
            snaps = recent_changes(session, snapshots=7, per_snapshot=200)
        return page(request, "changes.html", snapshots=snaps)

    @app.get("/about", response_class=HTMLResponse)
    def about(request: Request) -> HTMLResponse:
        return page(request, "about.html")

    @app.get("/healthz")
    def healthz() -> JSONResponse:
        info = register_info()
        return JSONResponse(
            {
                "status": "ok",
                "version": __version__,
                "register_date": info["register_date"].isoformat()
                if info["register_date"]
                else None,
                "agent_available": agent is not None,
            }
        )

    return app
