"""Run eval systems over the case files and write evals/results/*.json and evals/report.md."""

import json
import logging
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from sponsorlens.evaluation.baseline import baseline_predict
from sponsorlens.evaluation.metrics import score_soc_runs, score_sponsor_runs
from sponsorlens.register.ingest import latest_snapshot
from sponsorlens.soc.eligibility import EligibilityDataMissing, check_occupation_eligibility
from sponsorlens.soc.ingest import CODING_INDEX, latest_reference_snapshot
from sponsorlens.soc.retrieval import retrieve_soc_candidates

log = logging.getLogger(__name__)

SPONSOR_SYSTEMS = ("baseline", "baseline_oracle", "agent")
SOC_SYSTEMS = ("soc_fuzzy", "soc_retrieval", "soc_agent")
PAID_SYSTEMS = {"agent", "soc_agent"}
SYSTEM_LABELS = {
    "baseline": "Fuzzy-only baseline (regex extraction)",
    "baseline_oracle": "Fuzzy-only baseline (employer name given)",
    "agent": "Agent",
    "soc_fuzzy": "Fuzzy title match only",
    "soc_retrieval": "Fuzzy + embeddings, no model",
    "soc_agent": "classify_soc (retrieval + model)",
}


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _eligibility_status(session: Session, code: str | None, case: dict[str, Any]) -> str | None:
    if not code:
        return None
    try:
        return check_occupation_eligibility(
            session, code, salary=case.get("salary"), hours=case.get("hours")
        ).status
    except EligibilityDataMissing, ValueError:
        return None


# ---- predictors -----------------------------------------------------------------------------


def predict_baseline(
    session_factory: sessionmaker[Session], case: dict[str, Any], oracle: bool
) -> dict[str, Any]:
    with session_factory() as session:
        p = baseline_predict(
            session, case["advert"], case.get("advert_employer"), use_oracle=oracle
        )
    return {
        "verdict": p.verdict,
        "confidence": p.confidence,
        "sponsors": p.sponsors,
        "employer": p.employer,
    }


def predict_soc_retrieval(
    session_factory: sessionmaker[Session], case: dict[str, Any], embedder: Any
) -> dict[str, Any]:
    with session_factory() as session:
        r = retrieve_soc_candidates(
            session, case["job_title"], case["duties"], embedder=embedder, k=3
        )
        codes = [c.soc_code for c in r.candidates]
        return {
            "codes": codes,
            "eligibility_status": _eligibility_status(session, codes[0] if codes else None, case),
            "expected_eligibility_status": _eligibility_status(
                session, case["expected_codes"][0], case
            ),
        }


def make_agent_predictor(
    session_factory: sessionmaker[Session], settings: Any
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    from sponsorlens.agent.loop import AgentError, run_agent
    from sponsorlens.agent.tools import ToolContext
    from sponsorlens.cli import make_anthropic_client
    from sponsorlens.companies_house import CompaniesHouseClient
    from sponsorlens.http import make_client
    from sponsorlens.soc.embeddings import FastEmbedder

    client = make_anthropic_client(settings)
    http = make_client()
    embedder = FastEmbedder(cache_dir=settings.data_dir / "models")
    ch_key = (
        settings.companies_house_api_key.get_secret_value()
        if settings.companies_house_api_key
        else None
    )

    def predict(case: dict[str, Any]) -> dict[str, Any]:
        ctx = ToolContext(
            session_factory=session_factory,
            companies_house=CompaniesHouseClient(ch_key, session_factory, http=http),
            http=http,
            embedder=embedder,
        )
        try:
            run = run_agent(
                case["advert"],
                ctx=ctx,
                client=client,
                model=settings.anthropic_model,
                effort=settings.anthropic_effort,
                max_steps=settings.agent_max_steps,
            )
        except AgentError as exc:
            return {"error": str(exc), "cost_usd": 0.0}
        v = run.verdict
        return {
            "verdict": v.verdict.value,
            "confidence": v.confidence,
            "sponsors": [s.organisation_name for s in v.matched_sponsors],
            "employer": v.advert.employer_name,
            "steps": run.steps,
            "tools": [t["name"] for t in run.tool_calls],
            "cost_usd": run.cost_usd,
            "latency_s": run.latency_s,
        }

    return predict


def make_soc_agent_predictor(
    session_factory: sessionmaker[Session], settings: Any
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    from sponsorlens.agent.loop import Usage, _cost
    from sponsorlens.cli import make_anthropic_client
    from sponsorlens.soc.classify import classify_soc
    from sponsorlens.soc.embeddings import FastEmbedder

    client = make_anthropic_client(settings)
    embedder = FastEmbedder(cache_dir=settings.data_dir / "models")

    def predict(case: dict[str, Any]) -> dict[str, Any]:
        with session_factory() as session:
            r = classify_soc(
                case["job_title"],
                case["duties"],
                session=session,
                embedder=embedder,
                client=client,
                model=settings.anthropic_model,
            )
            codes = [p.soc_code for p in r.candidates]
            usage = Usage(**r.usage)
            return {
                "codes": codes,
                "confidences": [p.confidence for p in r.candidates],
                "low_confidence": r.low_confidence,
                "eligibility_status": None
                if r.low_confidence
                else _eligibility_status(session, codes[0] if codes else None, case),
                "expected_eligibility_status": _eligibility_status(
                    session, case["expected_codes"][0], case
                ),
                "cost_usd": round(_cost(settings.anthropic_model, usage), 6),
            }

    return predict


# ---- running --------------------------------------------------------------------------------


def run_system(
    system: str,
    cases: list[dict[str, Any]],
    predict: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    confirm_cost: Callable[[float, int], bool] | None = None,
) -> dict[str, Any]:
    preds: dict[str, dict[str, Any]] = {}
    started = time.perf_counter()
    for i, case in enumerate(cases):
        preds[case["id"]] = predict(case)
        if i == 0 and confirm_cost is not None and len(cases) > 1:
            first = preds[case["id"]].get("cost_usd", 0.0)
            if not confirm_cost(first * len(cases), len(cases)):
                raise SystemExit("Cancelled before spending more.")
    return {
        "system": system,
        "label": SYSTEM_LABELS.get(system, system),
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "n": len(cases),
        "elapsed_s": round(time.perf_counter() - started, 1),
        "cost_usd": round(sum(p.get("cost_usd", 0.0) for p in preds.values()), 4),
        "preds": preds,
    }


def interactive_confirm(estimate: float, n: int) -> bool:
    msg = f"First case done. Estimated total for {n} cases: ~${estimate:.2f}. Continue? [y/N] "
    if not sys.stdin.isatty():
        print(msg + "(not a terminal; re-run with --yes to proceed)")
        return False
    return input(msg).strip().lower() in ("y", "yes")


def save_result(result: dict[str, Any], results_dir: Path, meta: dict[str, Any]) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / f"{result['system']}.json"
    path.write_text(json.dumps({**meta, **result}, indent=1), encoding="utf-8")
    return path


def data_meta(session_factory: sessionmaker[Session]) -> dict[str, Any]:
    with session_factory() as session:
        snap = latest_snapshot(session)
        idx = latest_reference_snapshot(session, CODING_INDEX)
    return {
        "register_date": snap.register_date.isoformat() if snap else None,
        "soc_index_version": idx.published if idx else None,
    }


# ---- report ---------------------------------------------------------------------------------


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{x * 100:.0f}%"


def _num(x: float | None, digits: int = 3) -> str:
    return "-" if x is None else f"{x:.{digits}f}"


def build_report(
    cases: list[dict[str, Any]], soc_cases: list[dict[str, Any]], results_dir: Path
) -> str:
    results = {
        p.stem: json.loads(p.read_text(encoding="utf-8"))
        for p in sorted(results_dir.glob("*.json"))
    }
    lines = ["# SponsorLens UK - eval report", ""]
    lines.append(
        f"Generated {datetime.now(UTC):%Y-%m-%d %H:%M} UTC from `evals/results/`. "
        f"Sponsor cases: {len(cases)}; SOC cases: {len(soc_cases)}."
    )
    lines.append("")

    sponsor = [(s, results[s]) for s in SPONSOR_SYSTEMS if s in results]
    lines += ["## Sponsor-licence verdicts", ""]
    if not sponsor:
        lines.append("_No sponsor results yet._")
    else:
        scored = {s: score_sponsor_runs(cases, r["preds"]) for s, r in sponsor}
        lines += [
            "| System | n | Verdict accuracy | Lenient accuracy | Match precision | Match recall | Brier | ECE | Cost | Run |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for s, r in sponsor:
            m = scored[s]
            lines.append(
                f"| {r['label']} | {m['n']} | {_pct(m['verdict_accuracy'])} | {_pct(m['verdict_accuracy_lenient'])} | "
                f"{_pct(m['match_precision'])} | {_pct(m['match_recall'])} | {_num(m['brier'])} | {_num(m['ece'])} | "
                f"${r.get('cost_usd', 0):.2f} | {r['run_at'][:10]} |"
            )
        lines += [
            "",
            "**Lenient accuracy** also accepts a verdict listed in the case's `acceptable_verdicts` "
            "(e.g. `likely_match` where the label is `licensed_match` for a trading-name match). "
            "Calibration uses lenient correctness.",
            "",
        ]
        cats = sorted({c["category"] for c in cases})
        lines += [
            "### By category (strict / lenient)",
            "",
            "| Category | n | " + " | ".join(r["label"] for _, r in sponsor) + " |",
            "|---|---|" + "---|" * len(sponsor),
        ]
        for cat in cats:
            row = [cat, str(sum(1 for c in cases if c["category"] == cat))]
            for s, _ in sponsor:
                b = scored[s]["by_category"].get(cat)
                row.append(f"{_pct(b['strict'])} / {_pct(b['lenient'])}" if b else "-")
            lines.append("| " + " | ".join(row) + " |")
        lines.append("")
        for s, r in sponsor:
            m = scored[s]
            lines += [
                f"### Calibration: {r['label']}",
                "",
                "| Confidence bin | n | Mean confidence | Accuracy |",
                "|---|---|---|---|",
            ]
            lines += [
                f"| {b['bin']} | {b['n']} | {b['mean_confidence']:.2f} | {_pct(b['accuracy'])} |"
                for b in m["reliability"]
            ]
            wrong = [
                f"{c['id']} ({c['category']}): expected `{c['expected_verdict']}`, got "
                f"`{r['preds'][c['id']].get('verdict', 'error')}`"
                for c in cases
                if c["id"] in r["preds"]
                and r["preds"][c["id"]].get("verdict") not in c["acceptable_verdicts"]
            ]
            if wrong:
                lines += ["", f"Misses ({len(wrong)}): " + "; ".join(wrong)]
            lines.append("")

    soc = [(s, results[s]) for s in SOC_SYSTEMS if s in results]
    lines += ["## Role classification (SOC 2020)", ""]
    if not soc:
        lines.append("_No SOC results yet._")
    else:
        lines += [
            "| System | n | Top-1 | Top-3 | Vague titles top-1 / top-3 | CASCOT top-1 | CASCOT top-3 | Eligibility status accuracy | Cost |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for _s, r in soc:
            m = score_soc_runs(soc_cases, r["preds"])
            cascot = f"(n={m['cascot_n']})" if m["cascot_n"] else "(no labels yet)"
            lines.append(
                f"| {r['label']} | {m['n']} | {_pct(m['top1'])} | {_pct(m['top3'])} | "
                f"{_pct(m['vague_top1'])} / {_pct(m['vague_top3'])} | {_pct(m['cascot_top1'])} {cascot} | "
                f"{_pct(m['cascot_top3'])} | {_pct(m['eligibility_accuracy'])} | ${r.get('cost_usd', 0):.2f} |"
            )
        lines += [
            "",
            "Top-1/Top-3 are against our hand labels (`expected_codes`, any listed alternative counts). "
            "CASCOT agreement uses `cascot_code`, filled in by hand from CascotWeb (never called by the app). "
            "Eligibility status accuracy compares the status for the predicted top code with the status for "
            "the expected code.",
            "",
        ]

    metas = {
        k: v
        for r in results.values()
        for k, v in r.items()
        if k in ("register_date", "soc_index_version")
    }
    lines += [
        "## Data",
        "",
        f"- Register date: {metas.get('register_date', '-')}",
        f"- SOC coding index: {metas.get('soc_index_version', '-')}",
        "- Labels were written against the register of 2026-11-27; a later register can change the right answer.",
        "",
    ]
    return "\n".join(lines)
