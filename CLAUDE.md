# CLAUDE.md — SponsorLens UK

## Project summary
A public web tool. A user pastes a UK job advert (text or a URL), and an AI agent decides whether the hiring employer holds a UK sponsor licence (Home Office *Register of licensed sponsors: workers*). It returns a validated verdict with evidence, a confidence score and caveats. The full spec is in `SPEC.md`, and decisions are logged in `SPEC.md` § Decisions.

## Stack
- Python 3.14, managed with **uv** (uses the system python.org interpreter: `python-preference = "system"`)
- FastAPI + Jinja2 + HTMX (no login)
- SQLAlchemy 2.x + Alembic; SQLite locally, Postgres in production
- rapidfuzz for fuzzy matching
- Anthropic Python SDK (tool use); model from `ANTHROPIC_MODEL` (default `claude-sonnet-5-5`)
- Companies House public data API
- pytest (+ respx for HTTP mocking)

## How to run / test
```powershell
uv sync                                   # install deps (creates .venv with Python 3.14)
uv run pytest                             # unit tests (no network, no API credits)
uv run alembic upgrade head               # apply DB migrations (ingest also does this)
uv run python -m sponsorlens ingest       # download today's register, snapshot + diff
uv run python -m sponsorlens ingest --file path.csv          # ingest a local CSV
uv run python -m sponsorlens search "Tesco Stores" --town Welwyn   # fuzzy register search (--json)
uv run python -m sponsorlens changes      # licences added/removed in recent snapshots
uv run python -m sponsorlens serve --reload   # web app on http://127.0.0.1:8000 (basic mode without an Anthropic key)
uv run python -m sponsorlens ingest-soc   # snapshot SOC coding index + Appendix tables, embed index (~3 min)
uv run python -m sponsorlens eligibility 2131 --salary 52000 --hours 37.5   # free, no API
uv run ruff format; uv run ruff check     # format + lint
uv run python -m sponsorlens check "<advert text or URL>"   # agent verdict - COSTS API CREDITS
uv run python -m sponsorlens check --file advert.txt --json    # from a file, full JSON run
uv run python evals/run.py                # free: baselines + SOC retrieval, rebuilds evals/report.md
uv run python evals/run.py --systems agent soc_agent --limit 3   # paid smoke run - COSTS API CREDITS (asks first)
uv run python evals/run.py --report-only  # rebuild report.md from evals/results/
```
Config comes from `.env` (see `.env.example`): `DATABASE_URL`, `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`, `COMPANIES_HOUSE_API_KEY`.

## Coding conventions
- Code lives in `src/sponsorlens/`, tests in `tests/` mirroring the module layout.
- Type hints everywhere. Use Pydantic models at boundaries (tool inputs/outputs, `Verdict`, config).
- Agent tools return structured JSON-serialisable data, never free text.
- Unit tests make **no real network calls**. Mock HTTP with respx and use small CSV fixtures under `tests/fixtures/`.
- TDD where practical: write the failing test first.
- Never assume external data shapes (CSV headers, API fields). Verify them against the real source, and fail loudly on drift.
- Keep it cross-platform (Windows dev machine): use `pathlib`, no shell-specific scripts.
- Formatting/linting: `ruff format` and `ruff check`.
- Small, focused commits with clear imperative messages.

## External services rules
- **Never call or scrape CascotWeb (`cascotweb.warwick.ac.uk`)** from app code, scripts, tests or tooling. The owner uses it by hand only, to fill `cascot_code` in `evals/soc_cases.jsonl`.
- Data sources (GOV.UK, ONS, Companies House) must be verified against the live source before relying on them, and fetched politely (short timeouts, caching, a generic User-Agent).

## Privacy rules
- Never store pasted advert text by default. Log only anonymised metrics.
- Secrets only in `.env` (git-ignored) or host secret stores. Never commit them.

## Workflow rule
**Stop at the end of each milestone and wait for my review.** Don't start the next milestone without an explicit OK.
Ask me about decisions that are genuinely mine (hosting, costs). Otherwise choose sensibly and log the choice in `SPEC.md` § Decisions.
