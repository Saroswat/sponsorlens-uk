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
