"""Command-line interface: `python -m sponsorlens <command>`."""

import json
import logging
from pathlib import Path
from typing import Annotated

import typer

from sponsorlens.config import get_settings
from sponsorlens.db import ensure_schema, make_engine, make_session_factory

app = typer.Typer(help="SponsorLens UK: UK sponsor licence lookup.", no_args_is_help=True)


def _setup(verbose: bool):  # type: ignore[no-untyped-def]
    logging.basicConfig(
        level=logging.INFO if verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = get_settings()
    engine = make_engine(settings.database_url)
    ensure_schema(engine)
    return settings, make_session_factory(engine)


@app.command()
def ingest(
    file: Annotated[
        Path | None,
        typer.Option(help="Ingest a local register CSV instead of downloading today's."),
    ] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = True,
) -> None:
    """Download the latest register, store a snapshot and record licences added/removed."""
    from datetime import UTC, datetime

    from sponsorlens.http import make_client
    from sponsorlens.register.ingest import ingest_file, run_ingest

    settings, session_factory = _setup(verbose)
    if file is not None:
        with session_factory() as session:
            now = datetime.now(UTC)
            result = ingest_file(
                session,
                file,
                source_url=file.resolve().as_uri(),
                register_date=now.date(),
                fetched_at=now,
            )
    else:
        with make_client() as client:
            result = run_ingest(
                session_factory, client, settings.raw_dir, keep_raw=settings.raw_keep
            )
    typer.echo(result.model_dump_json(indent=2))


@app.command()
def search(
    name: Annotated[str, typer.Argument(help="Employer name to look up.")],
    town: Annotated[str | None, typer.Option(help="Town or city from the advert.")] = None,
    limit: Annotated[int, typer.Option(min=1, max=50)] = 10,
    as_json: Annotated[bool, typer.Option("--json", help="Print raw JSON.")] = False,
) -> None:
    """Fuzzy-search the register (the agent's search_register tool)."""
    from sponsorlens.search import search_register

    _, session_factory = _setup(verbose=False)
    with session_factory() as session:
        result = search_register(session, name, town=town, limit=limit)
    if as_json:
        typer.echo(result.model_dump_json(indent=2))
        return
    if result.snapshot_id is None:
        typer.echo("No register loaded yet. Run: python -m sponsorlens ingest")
        raise typer.Exit(1)
    typer.echo(
        f"Register of {result.register_date}; query normalised to '{result.query_normalised}'"
    )
    if not result.candidates:
        typer.echo("No candidates.")
    for c in result.candidates:
        town_flag = {True: " [town match]", False: " [other town]", None: ""}[c.town_match]
        alias = " (matched trading name)" if c.matched_on == "trading_name" else ""
        places = "; ".join(
            f"{loc.town}{', ' + loc.county if loc.county else ''}" for loc in c.locations[:4]
        )
        more = f" +{len(c.locations) - 4} more" if len(c.locations) > 4 else ""
        typer.echo(f"{c.score:5.1f}  {c.organisation_name}{alias}{town_flag}")
        typer.echo(f"       {places}{more} | {', '.join(c.routes)}")


@app.command()
def changes(
    snapshots: Annotated[int, typer.Option(min=1, max=60)] = 3,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Show licences added and removed in recent snapshots."""
    from sponsorlens.register.changes import recent_changes

    _, session_factory = _setup(verbose=False)
    with session_factory() as session:
        result = recent_changes(session, snapshots=snapshots)
    if as_json:
        typer.echo(json.dumps([c.model_dump(mode="json") for c in result], indent=2))
        return
    for c in result:
        label = " (baseline)" if c.is_baseline else ""
        typer.echo(
            f"{c.register_date}{label}: {c.licence_count} licences, "
            f"+{c.added_count} / -{c.removed_count}"
        )
        for lic in c.added[:20]:
            typer.echo(f"   + {lic.organisation_name} ({lic.town}) {lic.route}")
        for lic in c.removed[:20]:
            typer.echo(f"   - {lic.organisation_name} ({lic.town}) {lic.route}")


def make_anthropic_client(settings):  # type: ignore[no-untyped-def]
    """Anthropic client; uses ANTHROPIC_API_KEY from .env if set, else the SDK's own lookup."""
    import anthropic

    key = settings.anthropic_key
    return anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()


def _print_verdict(run) -> None:  # type: ignore[no-untyped-def]
    v = run.verdict
    a = v.advert
    typer.echo(f"\nVerdict:    {v.verdict.value}   (confidence {v.confidence:.2f})")
    employer = a.employer_name or "unknown"
    if a.employer_is_recruiter:
        employer += f"  [via recruiter: {a.recruiter_name or 'unnamed'}]"
    typer.echo(f"Employer:   {employer}")
    typer.echo(f"Role:       {a.role_title or '-'}  |  Location: {a.location or '-'}")
    typer.echo(f"Sponsorship in advert: {a.sponsorship_statement}")
    if v.matched_sponsors:
        typer.echo("\nRegister match(es):")
        for s in v.matched_sponsors:
            place = s.town + (f", {s.county}" if s.county else "")
            typer.echo(f"  - {s.organisation_name} ({place}) score {s.match_score:.0f}")
            typer.echo(f"    {', '.join(s.routes)} | {', '.join(s.type_ratings)}")
    if v.companies_house:
        typer.echo("\nCompanies House:")
        for c in v.companies_house:
            prev = f"; previously {', '.join(c.previous_names)}" if c.previous_names else ""
            typer.echo(f"  - {c.company_name} ({c.company_number}, {c.company_status}){prev}")
            typer.echo(f"    {c.how_used}")
    typer.echo(f"\nWhy: {v.reason}")
    typer.echo("\nCaveats:")
    for c in v.caveats:
        typer.echo(f"  - {c}")
    if v.soc_candidates:
        typer.echo("\nRole (SOC 2020, indicative):")
        for p in v.soc_candidates:
            typer.echo(f"  - {p.soc_code} {p.title} (confidence {p.confidence:.2f}): {p.reason}")
    if v.occupation_eligibility:
        e = v.occupation_eligibility
        s = e.salary
        typer.echo(f"  Eligibility: {e.status} (tables {', '.join(e.tables) or '-'})")
        if s.going_rate:
            line = f"  Going rate GBP {s.going_rate:,}"
            if s.going_rate_pro_rated and s.hours:
                line += f" (pro-rated {s.going_rate_pro_rated:,.0f} for {s.hours:g}h)"
            line += f"; general threshold GBP {s.general_threshold:,}"
            typer.echo(line)
        if s.advertised_salary is not None and s.meets_both is not None:
            verdict = "meets both" if s.meets_both else f"short by GBP {s.shortfall:,.0f}"
            typer.echo(f"  Advertised GBP {s.advertised_salary:,.0f}: {verdict}")
    elif v.soc_low_confidence:
        typer.echo("  No eligibility answer: role classification was not confident.")
    if v.register_date:
        typer.echo(f"\nRegister date: {v.register_date}")
    typer.echo(
        f"[{run.steps} steps, {len(run.tool_calls)} tool calls, {run.latency_s:.1f}s, "
        f"~${run.cost_usd:.4f}{', step limit hit' if run.hit_step_limit else ''}]"
    )


@app.command()
def check(
    advert: Annotated[
        str | None, typer.Argument(help="Advert text or URL. Omit to use --file or stdin.")
    ] = None,
    file: Annotated[Path | None, typer.Option(help="Read the advert text from a file.")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print the full run as JSON.")] = False,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
) -> None:
    """Ask the agent whether an advert's employer holds a sponsor licence (uses API credits)."""
    import sys

    import httpx

    from sponsorlens.agent.loop import AgentError, run_agent
    from sponsorlens.agent.tools import ToolContext
    from sponsorlens.companies_house import CompaniesHouseClient
    from sponsorlens.http import make_client

    if advert is None:
        advert = file.read_text(encoding="utf-8") if file else sys.stdin.read()
    if not advert or not advert.strip():
        typer.echo("No advert text given.", err=True)
        raise typer.Exit(2)

    settings, session_factory = _setup(verbose)
    ch_key = settings.companies_house_key
    if not ch_key:
        typer.echo(
            "Note: COMPANIES_HOUSE_API_KEY not set; running without Companies House.", err=True
        )

    with make_client() as http:
        from sponsorlens.soc.embeddings import FastEmbedder

        ctx = ToolContext(
            session_factory=session_factory,
            companies_house=CompaniesHouseClient(ch_key, session_factory, http=http),
            http=http,
            embedder=FastEmbedder(cache_dir=settings.data_dir / "models"),
        )
        try:
            run = run_agent(
                advert,
                ctx=ctx,
                client=make_anthropic_client(settings),
                model=settings.anthropic_model,
                effort=settings.anthropic_effort,
                max_steps=settings.agent_max_steps,
            )
        except AgentError as exc:
            typer.echo(f"Agent failed: {exc}", err=True)
            raise typer.Exit(1) from exc
        except httpx.HTTPError as exc:
            typer.echo(f"Network error: {exc}", err=True)
            raise typer.Exit(1) from exc
        except Exception as exc:  # anthropic SDK errors: auth, rate limit, server
            import anthropic

            if isinstance(exc, anthropic.AuthenticationError):
                typer.echo(
                    "Anthropic rejected the API key. Set ANTHROPIC_API_KEY in .env.", err=True
                )
            elif isinstance(exc, anthropic.RateLimitError):
                typer.echo("Anthropic rate limit reached; try again shortly.", err=True)
            elif isinstance(exc, anthropic.APIStatusError):
                typer.echo(f"Anthropic API error {exc.status_code}: {exc.message}", err=True)
            elif isinstance(exc, anthropic.APIConnectionError):
                typer.echo("Could not reach the Anthropic API.", err=True)
            else:
                raise
            raise typer.Exit(1) from exc

    if as_json:
        typer.echo(run.model_dump_json(indent=2))
    else:
        _print_verdict(run)


@app.command("ingest-soc")
def ingest_soc(
    skip_embeddings: Annotated[bool, typer.Option(help="Don't compute embeddings.")] = False,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = True,
) -> None:
    """Snapshot the ONS SOC coding index and Appendix Skilled Occupations; embed the index."""
    from datetime import UTC, datetime

    from sponsorlens.http import make_client
    from sponsorlens.soc.embeddings import FastEmbedder, compute_index_embeddings
    from sponsorlens.soc.ingest import ingest_appendix, ingest_coding_index
    from sponsorlens.soc.sources import (
        APPENDIX_SKILLED_OCCUPATIONS_URL,
        APPENDIX_SKILLED_WORKER_URL,
        ONS_HOST,
        discover_coding_index,
        download,
    )

    settings, session_factory = _setup(verbose)
    now = datetime.now(UTC)
    with make_client() as client:
        found = discover_coding_index(client)
        path, sha = download(
            client, found.url, settings.raw_dir, "soc_coding_index", ".xlsx", {ONS_HOST}
        )
        with session_factory() as session:
            r1 = ingest_coding_index(
                session, path, source_url=found.url, retrieved_at=now, sha256=sha
            )
        typer.echo(r1.model_dump_json())

        aso = client.get(APPENDIX_SKILLED_OCCUPATIONS_URL)
        aso.raise_for_status()
        asw = client.get(APPENDIX_SKILLED_WORKER_URL)
        asw.raise_for_status()
        with session_factory() as session:
            r2 = ingest_appendix(session, aso.json(), asw.json(), retrieved_at=now)
        typer.echo(r2.model_dump_json())

    if not skip_embeddings:
        embedder = FastEmbedder(cache_dir=settings.data_dir / "models")
        with session_factory() as session:
            n = compute_index_embeddings(session, embedder)
        typer.echo(f"embedded {n} index entries")


@app.command()
def eligibility(
    soc_code: Annotated[str, typer.Argument(help="4-digit SOC 2020 code.")],
    salary: Annotated[float | None, typer.Option(help="Annual salary in GBP.")] = None,
    hours: Annotated[float | None, typer.Option(help="Weekly hours.")] = None,
) -> None:
    """Indicative occupation eligibility and salary check (no API calls)."""
    from sponsorlens.soc.eligibility import EligibilityDataMissing, check_occupation_eligibility

    _, session_factory = _setup(verbose=False)
    try:
        with session_factory() as session:
            result = check_occupation_eligibility(session, soc_code, salary=salary, hours=hours)
    except (ValueError, EligibilityDataMissing) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    typer.echo(result.model_dump_json(indent=2))


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Interface to bind.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port.")] = 8000,
    reload: Annotated[bool, typer.Option(help="Auto-reload on code changes (dev).")] = False,
) -> None:
    """Run the web app."""
    import os

    import uvicorn

    port = int(os.environ.get("PORT", port))  # hosts like Render/Fly/Cloud Run set PORT
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    uvicorn.run(
        "sponsorlens.web.app:create_app",
        factory=True,
        host=host,
        port=port,
        reload=reload,
        proxy_headers=get_settings().trust_proxy_headers,
        log_level="info",
    )
