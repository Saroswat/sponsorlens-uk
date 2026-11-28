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
- From Milestone 2b: an indicative **role-eligibility** check (SOC candidates, occupation eligibility, salary vs going rate). See §6b.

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

## 6b. Role eligibility (Milestone 2b)

Extend the verdict with an **indicative** check of whether the advertised role could be sponsored.

### 6b.1 Data sources
Verify each source, its licence and format before relying on it. Ingest both with dated snapshots, like the register.

| Source | What we take | Location (checked 2026-11-28) | Licence |
|---|---|---|---|
| **ONS SOC 2020 Volume 2: the coding index** | Job titles mapped to SOC 2020 unit groups (4-digit codes) | ONS page `.../standardoccupationalclassificationsoc/soc2020/soc2020volume2codingrulesandconventions`, which links an Excel file (`soc2020volume2thecodingindexexcel20260827v4.xlsx`) and a zip. The filename changes with each version, so discover it from the page | Open Government Licence (to confirm on the page before the first ingest) |
| **GOV.UK Immigration Rules Appendix Skilled Occupations** | Eligible SOC 2020 codes, which table each is in, example job titles, going rates | GOV.UK Content API: `https://www.gov.uk/api/content/guidance/immigration-rules/immigration-rules-appendix-skilled-occupations` (HTML tables in `details.body`) | Open Government Licence (Crown copyright) |

The Appendix as of 2026-11-28 (last changed 2025-11-11, HC 1333) has 11 tables:
- **Table 1:** RQF 6+ occupations, going rates from the median of ASHE (the Annual Survey of Hours and Earnings); columns for Skilled Worker options A–E
- **Table 2:** going rates from the 25th percentile of ASHE, for Skilled Worker options F–J, Global Business Mobility and Scale-up
- **Table 3:** health and education occupations paid on national pay scales
- **Tables 4–5:** healthcare bands and education roles by nation
- **Table 6:** occupations that are **not eligible**
- **Tables 1a, 2a, 2aa, 2b, 3a:** transitional. They apply only to people who already held permission under the rules in force before 22 July 2025.

Parse the tables into a structured table (SOC code, title, table ID, each going-rate column, hourly rate, PhD-points flag) and record the **retrieval date** and the page's `public_updated_at`. As with the register CSV, fail loudly if table headings or columns drift.

### 6b.2 New agent tools
| Tool | Behaviour |
|---|---|
| `classify_soc(job_title, duties_text)` | Retrieve the nearest coding-index entries using **fuzzy matching plus embeddings**, then let the model choose. Returns the **top 3** SOC 2020 codes, each with a confidence and a reason. It must use the duties, not just the title |
| `check_occupation_eligibility(soc_code, salary=None, hours=None)` | Eligible or not, which table, and the going rate. Compares the advertised salary with the going rate, pro-rated to 37.5 hours a week when hours are given. Unless the advert indicates otherwise, it assumes a **new applicant**, so transitional tables are reported as such rather than used as the main answer |

### 6b.3 Verdict additions
- `soc_candidates`: the top 3 codes, each with title, confidence and reason
- `occupation_eligibility`: eligible / not eligible / unknown, the table, and the transitional caveat where relevant
- `salary_vs_going_rate`: advertised salary, pro-rated figure, going rate, difference
- A caveat that the check is **indicative only**, with a link to the official GOV.UK tables

If SOC confidence is low, the verdict says so and gives **no** eligibility answer.

### 6b.4 CASCOT rule
**Never call or scrape CascotWeb (`cascotweb.warwick.ac.uk`) from the app or its tooling.** The owner uses it only by hand, to check eval labels.

### 6b.5 SOC evals
- `evals/soc_cases.jsonl`: **30+** made-up adverts (title + duties, optionally salary and hours), including vague titles such as "Project Manager", "Analyst" and "Consultant". Each case has our expected code(s) and an empty **`cascot_code`** field that the owner fills in by hand.
- `evals/report.md` reports SOC **top-1 and top-3 agreement with CASCOT** (on cases where `cascot_code` is filled in), plus eligibility accuracy.

### 6b.6 Open questions (owner decisions)
1. ~~**Embeddings provider.**~~ **Decided: local model** (owner, 2026-11-28). See Decisions #13.
2. ~~**General salary threshold.**~~ **Done as recommended:** parsed from Appendix Skilled Worker (Decisions #22).
3. ~~**Shortage lists.**~~ **Done as recommended:** flagged, not parsed (Decisions #22).

## 7. Milestones
Stop after each milestone for review.

1. **Data:** register ingest (dynamic URL), normalisation, DB schema, snapshot and diff, `search_register` with tests.
2. **Agent:** Companies House client with caching, the tool definitions, the agent loop, the `Verdict` schema, and a CLI: `python -m sponsorlens check "<advert text>"`.
2b. **Role eligibility:** ingest the SOC coding index and Appendix Skilled Occupations with dated snapshots, add the `classify_soc` and `check_occupation_eligibility` tools, add the verdict fields and caveat, and create `evals/soc_cases.jsonl` (see §6b).
3. **Evals:** the case sets (sponsor matching and SOC), the runner, and the baseline-vs-agent report including CASCOT agreement.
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
| 13 | 2026-11-28 | **Embeddings: local `fastembed` with `BAAI/bge-small-en-v1.5`** (384 dimensions, quantised ONNX, no API key; owner's choice over Voyage AI). The ingest job embeds the coding index once per snapshot and stores the vectors in the DB (≈30k × 384 float32 ≈ 46 MB); the web process lazy-loads the model and embeds only the query | Checked on Python 3.14 on 2026-11-28: installs cleanly (onnxruntime 1.32), 67 MB model download, ≈730 titles/s (≈40 s for 30k titles). Memory: about **+200 MB** in the web process once loaded, peak ≈325 MB while bulk-embedding. **Hosting implication for Milestone 5: plan for ≥ 1 GB RAM, or run embeddings only in the ingest job.** Quick check: with duties included, "Project Manager … CRM, sprints" ranked IT project manager first and "… site works, subcontractors" ranked construction first |
| 14 | 2026-11-28 | Companies House client: HTTP Basic (key as username, empty password), base `https://api.company-information.service.gov.uk`. Client-side sliding-window limiter at **500 per 5 min** per process (CH's limit is 600 per 5 min per app, then 429 and possible bans). All responses cached in a DB table `api_cache` (search 1 day, profile 7 days, 404 1 day); 429s are never cached | Verified against developer-specs on 2026-11-28. Search results don't expose previous names directly; the profile's `previous_company_names[]` does |
| 15 | 2026-11-28 | `fetch_advert`: http/https on default ports only; every hop must resolve to a public IP (blocks localhost, private ranges, cloud metadata = **SSRF protection**); redirects followed manually (max 4) with robots.txt re-checked per host; robots 4xx = allowed, 5xx/unreachable = disallowed (RFC 9309); 10 s timeout, 2 MB cap, HTML/text only, text truncated at 15k chars with a `truncated` flag; schema.org `JobPosting` JSON-LD extracted. The agent may only fetch URLs that appear in the user's own input | The URL comes from the public; a prompt-injected advert must not make the server fetch arbitrary or internal URLs |
| 16 | 2026-11-28 | **Manual agent loop** on the Messages API (not the beta tool runner): step cap (`AGENT_MAX_STEPS`, default 8), then one final call with `tool_choice: none` asking for a verdict from the evidence so far; Pydantic validation + **grounding** (every `matched_sponsors` name must have come from `search_register`, every company number from a Companies House tool), with errors sent back to the model as a correction step | Needed control the runner doesn't give: forced final answer, validation/grounding feedback, per-request token accounting |
| 17 | 2026-11-28 | Request shape for `claude-sonnet-5-5`: strict tools with `tool_choice` auto (forced tool choice is a 400 on this model); adaptive thinking (default; it cannot be disabled) with `output_config.effort` = `ANTHROPIC_EFFORT` (default **medium**, recommended starting point for multi-step tool use); final answer constrained by `output_config.format` = JSON schema of `VerdictDraft`; automatic prompt caching (`cache_control` ephemeral; static system prompt and tool list); **server-side refusal fallback enabled** (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`) | Per the current Claude API reference. Fallback means a declined request is retried on another model inside the same call |
| 18 | 2026-11-28 | The two standard caveats (licence ≠ sponsoring this role; not legal/immigration advice) and the register date are added by code to every verdict, never left to the model | They must always be present |
| 19 | 2026-11-28 | Metrics: one JSON log line per verdict on logger `sponsorlens.metrics` (verdict, confidence, steps, tool names, latency, tokens, estimated cost, model). Advert text, employer names and URLs are never logged | Privacy rules in §5 |
| 20 | 2026-11-28 | **SOC coding index**: ONS SOC 2020 Volume 2, Excel link discovered on the ONS page (only `www.ons.gov.uk`), **OGL v3.0** (confirmed in the page footer). Parsed from sheet "SOC2020 coding index" by column name (`SOC_2020`, `INDEXOCC`, `ADD`, `IND`, `D`, unit group title, natural-word-order title); missing columns abort. "See ..." cross-reference rows without a code are skipped. Stored as dated snapshots in `reference_snapshots` + `soc_index_entries` | Verified on Version 14 (27 Aug 2026): 32,439 coded entries (231 cross-references skipped) |
| 21 | 2026-11-28 | **Appendix Skilled Occupations** from the GOV.UK Content API, tables identified by their `<h2>` "Table N:" headings and columns by header text; Tables 1 and 6 required, missing/renamed going-rate column aborts. Tables 3/3a (national pay scales) keep their multi-grade text with **no single going-rate number**. Snapshot hash covers both appendix bodies | Verified 2026-11-28: 709 rules (Table 1: 91 codes, all with numeric rates); Table 3 cells list several grades, so a single number would mislead |
| 22 | 2026-11-28 | `check_occupation_eligibility` assumes a **new applicant on option A**: salary must meet both the general threshold (option A, parsed from Appendix Skilled Worker, currently GBP 41,700, annual, not pro-rated) and the Table 1 going rate pro-rated to the advertised hours (from 37.5 h); hours over 48 are not counted (SW 14.3). Statuses: `eligible`, `eligible_pay_scale` (Table 3), `transitional_only` (only in 1a/2a/2aa/2b/3a: flagged "may depend on the Temporary Shortage List"), `not_eligible` (Table 6), `not_listed`. PhD / new-entrant / Immigration Salary List options are mentioned, not assessed | Owner accepted the recommendations for open questions 2 and 3. Table 2 (options F-J) applies to transitional/GBM cases, not new standard applicants |
| 23 | 2026-11-28 | **SOC retrieval**: fuzzy (rapidfuzz WRatio on titles) + semantic (local embeddings of "title (ADD) in IND - unit group" vs "job title. duties"), fused by reciprocal rank, grouped by code with the **best** entry deciding (summing favoured codes with many index titles). 15 candidates go to the model. A duties-only extra query was tried and **dropped** (made vague titles worse) | Checked on real data: Project Manager splits 2131/2455 by duties; Analyst splits 3544/2422; the hardest case (Consultant -> 2431) is rank 8 of 15 |
| 24 | 2026-11-28 | **classify_soc** = retrieval + one structured-output model call (effort `low`, no tools, refusal fallback on) that returns up to 3 codes with confidence and reason; codes not in the candidate list are dropped (one retry if none valid); official unit group titles replace the model's. `low_confidence` when the top confidence is below **0.5**. Its tokens count toward the run's cost | Keeps the choice grounded in the ONS index; evaluable on its own against CASCOT |
| 25 | 2026-11-28 | Verdict role fields (`soc_candidates`, `occupation_eligibility`, `salary_vs_going_rate`) are filled **by code from tool results**. Eligibility is shown only if classify_soc ran, was not low-confidence, and the checked code is one it proposed; otherwise it's withheld with a caveat. The "indicative only" caveat with both GOV.UK links is added whenever eligibility is shown. Role eligibility never changes the sponsor-licence verdict | Spec 6b.3: no eligibility answer when SOC confidence is low |
| 26 | 2026-11-28 | **Sponsor eval cases** (`evals/cases.jsonl`, 50): 9 categories (exact legal name, trading name, brand to legal name, (UK)/suffix variants, same name in other towns, renamed companies, recruiter adverts, no-sponsorship adverts, not on the register). Expected sponsors are exact register names, checked against the 2026-11-27 register; renamed cases use real Companies House previous names; "not on register" cases use fictional names, half of them near-misses of real sponsors. Each case has `expected_verdict` plus `acceptable_verdicts` (e.g. `likely_match` accepted for a trading-name match); reports show strict and lenient accuracy | Real register rows, made-up advert text (spec §6). Fictional not-found employers avoid publicly asserting that a real company lacks a licence |
| 27 | 2026-11-28 | **Fuzzy-only baseline**: regex extraction of employer/town and of recruiter and no-sponsorship cues, then `search_register` with fixed rules (>= 95 licensed, 85-95 likely, two or more >= 95 without a single town match = ambiguous). An **oracle variant** receives the employer name as written, separating extraction errors from matching errors. The baseline is not tuned to the cases. SOC baselines: fuzzy title only, and fuzzy + embeddings without a model | Gives the agent a fair, free reference point. Calibration reported as Brier score, ECE (5 bins) and a reliability table, using lenient correctness |
| 28 | 2026-11-28 | `evals/run.py` runs free systems by default; paid systems (`agent`, `soc_agent`) need `--yes` or an interactive "continue?" after the first case, which shows the measured cost extrapolated to the full set. `--limit N` for smoke runs. Results in `evals/results/<system>.json` (committed); `evals/report.md` is rebuilt from them | Evals cost API credits (spec §6) |
| 29 | 2026-11-28 | **Web app**: FastAPI + Jinja2 (autoescaped) + HTMX 2.0.4 **vendored** into `static/` (no CDN), one `create_app()` factory with injectable runner/DB/limiter. Pages: `/` (paste box + URL box; HTMX swaps the verdict card in, plain form post works without JavaScript), `/changes`, `/about`, `/healthz` (GET/HEAD). Proper status codes (400/429/502/503) with htmx `responseHandling` set to swap 4xx/5xx. Strict CSP (`script-src 'self'`, no inline scripts/styles, `frame-ancestors 'none'`), `nosniff`, `no-referrer`, no OpenAPI/docs endpoints | Small, fast, accessible; no build step; self-hosted script keeps the CSP strict |
| 30 | 2026-11-28 | **Rate limiting** (in memory, per process): per visitor 3/min and 20/day keyed by a salted SHA-256 of the IP (never stored in clear), a global cap of 300 checks/day to bound API spend, and at most 4 checks running at once (503 "busy"). `X-Forwarded-For` is only trusted when `TRUST_PROXY_HEADERS=true`. All configurable via env | Public endpoint that spends API credits; single small instance |
| 31 | 2026-11-28 | **Basic mode**: when no valid Anthropic key is configured (blank, or not starting with `sk-ant-`), the app runs the fuzzy-only baseline on pasted text and labels it clearly as "Basic name match, not the AI check"; URL-only checks are refused with a message. Errors never show internal details; logs record only the exception type, never the advert | The site stays usable (and demoable) without API spend; found in browser testing that a blank or wrong-provider key was previously treated as configured |
