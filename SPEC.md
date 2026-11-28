# SponsorLens UK — Specification

## 1. Purpose

SponsorLens UK is a public web tool with an AI agent at its core. A user pastes a UK job advert (as text or a URL). The agent returns a **verdict** on whether the hiring employer holds a UK sponsor licence on the Home Office *Register of licensed sponsors: workers* (Worker / Temporary Worker routes), with evidence and a confidence score.

No login, no signup. Fast and simple.

## 2. Verdicts

| Value | Meaning |
|---|---|
| `licensed_match` | Confident match to a register row |
| `likely_match` | Probable match; the doubt must be explained |
| `ambiguous` | Several plausible register rows; all are listed |
| `not_found` | No plausible match after the full search |
| `advert_excludes_sponsorship` | The advert says no sponsorship is offered. Licence status is still reported |
| `employer_unknown` | The employer can't be identified, e.g. a recruiter advert with no named client |

### Every verdict includes
- The extracted **employer**, **role** and **location**.
- The matched **register row(s)**: organisation name, town/city, county, route, type & rating.
- **Companies House evidence** where it was used (company number, legal name, previous names, status).
- A **plain-English reason**.
- **Caveats**, always including:
  - Holding a sponsor licence does **not** mean the employer is sponsoring this particular role.
  - This is **not** legal or immigration advice.
- A **confidence score** (0–1).

## 3. Data sources

Verify each source against its real behaviour before relying on it.

### 3.1 Register of licensed sponsors: workers
- GOV.UK publication; the CSV is updated every working day.
- **The CSV URL changes**, so discover it dynamically:
  1. Primary: the GOV.UK Content API at `https://www.gov.uk/api/content/government/publications/register-of-licensed-sponsors-workers`. Read the current CSV attachment link from it.
  2. Fallback: parse the HTML publication page for the CSV attachment link.
- **Inspect the real column headers** rather than assuming them. Map them through an explicit, tested header map that fails loudly if the headers change.

### 3.2 Companies House public data API
- Endpoints: company search, company profile (including `previous_company_names`).
- API key in `.env` as `COMPANIES_HOUSE_API_KEY`.
- Check the official docs for auth (HTTP Basic, key as username) and rate limits, respect them, and cache responses.

## 4. Architecture

- **Language/runtime:** Python 3.14 (originally 3.12; see Decisions #3).
- **Web:** FastAPI with Jinja2 templates and HTMX. No SPA framework.
- **Database:** Postgres in production (Neon or similar), SQLite locally, via SQLAlchemy 2.x and Alembic migrations.
- **Matching:** `rapidfuzz` plus name normalisation (strip Ltd / Limited / PLC / (UK) / LLP and similar suffixes; normalise punctuation, case, whitespace, "&" ↔ "and", etc.) for candidate retrieval.
- **Agent:** Anthropic Python SDK with tool use.
  - Model from the `ANTHROPIC_MODEL` env var (default `claude-sonnet-5-5`).
  - Key from `ANTHROPIC_API_KEY`.
  - The loop has a **maximum step count** and must return a validated Pydantic `Verdict`.
  - When tools disagree or evidence is thin, the agent **lowers its confidence rather than guessing**.

### 4.1 Agent tools
Each tool is typed, unit-tested, and returns structured JSON.

| Tool | Purpose |
|---|---|
| `search_register(name, town=None, limit=10)` | Fuzzy candidate rows with scores |
| `companies_house_search(query)` | Find companies by name. Links trading names to legal names |
| `companies_house_profile(company_number)` | Company profile, including previous names |
| `fetch_advert(url)` | Only for user-supplied URLs. Obeys robots.txt, uses a short timeout, and if the page blocks us, says so and asks for pasted text |

### 4.2 Daily ingest job
1. Download the latest register (dynamic URL discovery).
2. Store a **dated snapshot**.
3. Compute a **diff** against the previous snapshot (licences added and removed).
4. Expose a **"recent changes"** page.
5. Schedule it with a GitHub Actions cron or the host's scheduler.

## 5. Privacy and safety
- Pasted adverts are **not stored** by default.
- Log only anonymised metrics: verdict, confidence, latency, token cost.
- No personal data.
- Rate-limit the public endpoint.
- Secrets live only in `.env` (git-ignored) and host secret stores.

## 6. Evals (a core feature)
- `evals/cases.jsonl`: **at least 40** hand-labelled cases covering:
  - trading name vs legal name
  - "(UK) Ltd" and other suffix variants
  - the same name in different towns
  - renamed companies (previous names)
  - recruiter adverts
  - "no sponsorship" adverts
  - companies not on the register

  Use **real public register entries** with **made-up advert text**.
- `evals/run.py` scores:
  - verdict accuracy
  - match precision / recall
  - calibration (confidence vs correctness)

  It compares a **fuzzy-only baseline** with **the agent** and writes `evals/report.md`.
- CI runs unit tests on every push. Agent evals run manually or on a schedule, because they cost API credits.

## 7. Milestones
Stop after each milestone for review.

1. **Data:** register ingest (dynamic URL), normalisation, DB schema, snapshot and diff, `search_register` with tests.
2. **Agent:** Companies House client with caching, the tool definitions, the agent loop, the `Verdict` schema, and a CLI: `python -m sponsorlens check "<advert text>"`.
3. **Evals:** the case set, the runner, and the baseline-vs-agent report.
4. **Web app:** paste box and URL box, verdict card with evidence, recent-changes page, disclaimers, rate limiting.
5. **Deploy:** Dockerfile; deploy to Render, Fly.io or Cloud Run (recommend one, with reasons); managed Postgres; daily ingest schedule; README with a Mermaid architecture diagram, eval results and a screenshot.

## 8. Ways of working
- Test-driven development where practical.
- Commit at each logical step with clear messages.
- Ask the owner when a decision is genuinely theirs (hosting, costs). Otherwise make sensible choices and record them under **Decisions** below.

## 9. Decisions

| # | Date | Decision | Rationale |
|---|---|---|---|
| 1 | 2026-11-28 | Manage the project with `uv` (`pyproject.toml` + `uv.lock`), Python pinned via `.python-version` | Cross-platform and fast |
| 2 | 2026-11-28 | Package layout: `src/sponsorlens/` | Keeps imports honest in tests; standard for uv projects |
| 3 | 2026-11-28 | **Python 3.14** instead of 3.12 (owner's choice). `[tool.uv] python-preference = "system"` uses the signed python.org interpreter locally; CI and Docker will use 3.14 images | Smart App Control on the dev machine blocked DLLs in uv's unsigned managed Python. The owner has since turned SAC off, but kept 3.14 |
| 4 | 2026-11-28 | Register CSV located via the GOV.UK Content API (`details.attachments[]` with `content_type: text/csv`), with HTML fallback that accepts only absolute `assets.publishing.service.gov.uk` `.csv` links (skips the relative `/csv-preview/` link). Downloads are restricted to that host | Verified against the live API and page on 2026-11-28 |
| 5 | 2026-11-28 | Expected CSV headers are exactly `Organisation Name`, `Town/City`, `County`, `Type & Rating`, `Route`. Any missing or extra header aborts ingest | Verified on the 2026-11-27 register (142,604 rows) |
| 6 | 2026-11-28 | Names containing `T/A`, `T/a`, `T.A.` or `Trading as` (8,650 licences) are split into a legal name and a trading name; both are indexed for search | Adverts often use the trading name |
| 7 | 2026-11-28 | A **licence** = organisation + town + county + type & rating + route (case- and whitespace-insensitive). Duplicate rows (611 on 2026-11-27, of which 392 are byte-identical) are collapsed | The register has no ID column; this is the finest grain it offers |
| 8 | 2026-11-28 | Store licences once, with `first_seen_snapshot_id` / `removed_snapshot_id`, instead of copying all ~142k rows per daily snapshot. The diff is the rows added/removed by a snapshot. A rating change shows as one removal plus one addition. A file is "unchanged" only if its SHA-256 equals the *latest* snapshot's (the register could revert to an older file). Each snapshot is written in one transaction | A full daily copy would outgrow a free Postgres tier (≈0.5 GB) in months |
| 9 | 2026-11-28 | Keep the last 14 raw CSVs in `data/raw/` (`RAW_KEEP`); the DB holds the history | ≈11 MB per file |
| 10 | 2026-11-28 | Alembic migrations live inside the package (`src/sponsorlens/migrations`) and run automatically before each ingest | Works the same locally, in Docker and in scheduled jobs |
| 11 | 2026-11-28 | `search_register` groups rows by organisation name (with all its locations and routes). Two stages: rapidfuzz `token_set_ratio` + `token_sort_ratio` retrieve ~300 aliases (legal and trading names), then `name_score` rescores by word coverage (95 for same words, −5 per extra word, −7 per typo-level word; a register name found only *inside* the query is capped at 85). A +5 town bonus applies only when the name score is ≥ 80. Score scale: ≥ 90 strong, 80–89 plausible, < 80 weak. In-memory index per snapshot | `WRatio` was tried first and rejected: on the real register it scored 90 for short names inside the query ("co" in "tesco", "ery" in "bakery"). Searches take ≈0.3 s; index build ≈2.5 s once per snapshot; no DB-specific fuzzy extension needed |
| 12 | 2026-11-28 | One organisation name can cover different companies in different towns (e.g. two unrelated "Acme Widgets Ltd"). Search returns all locations per name and flags `town_match`; telling them apart is left to the agent (with Companies House) | The register has no company number |
