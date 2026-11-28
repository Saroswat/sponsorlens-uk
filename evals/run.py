"""Run SponsorLens evals and write evals/report.md.

    uv run python evals/run.py                       # free systems: baselines + SOC retrieval
    uv run python evals/run.py --systems agent --limit 3   # paid: asks before spending (or --yes)
    uv run python evals/run.py --report-only         # rebuild report.md from evals/results/

Paid systems (agent, soc_agent) call the Anthropic API and cost money.
"""

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "src"))

from sponsorlens.config import get_settings  # noqa: E402
from sponsorlens.db import ensure_schema, make_engine, make_session_factory  # noqa: E402
from sponsorlens.evaluation import runner  # noqa: E402

FREE = ["baseline", "baseline_oracle", "soc_fuzzy", "soc_retrieval"]


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--systems",
        nargs="+",
        default=FREE,
        choices=list(runner.SPONSOR_SYSTEMS + runner.SOC_SYSTEMS),
    )
    ap.add_argument("--cases", type=Path, default=ROOT / "cases.jsonl")
    ap.add_argument("--soc-cases", type=Path, default=ROOT / "soc_cases.jsonl")
    ap.add_argument("--results", type=Path, default=ROOT / "results")
    ap.add_argument("--report", type=Path, default=ROOT / "report.md")
    ap.add_argument("--limit", type=int, help="Only the first N cases (smoke runs).")
    ap.add_argument("--yes", action="store_true", help="Run paid systems without asking.")
    ap.add_argument("--report-only", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(level=logging.WARNING)
    cases = runner.load_jsonl(args.cases)
    soc_cases = runner.load_jsonl(args.soc_cases)

    if not args.report_only:
        settings = get_settings()
        engine = make_engine(settings.database_url)
        ensure_schema(engine)
        sf = make_session_factory(engine)
        meta = runner.data_meta(sf)
        embedder = None
        for system in args.systems:
            subset = (soc_cases if system.startswith("soc_") else cases)[: args.limit]
            confirm = (
                None
                if args.yes or system not in runner.PAID_SYSTEMS
                else runner.interactive_confirm
            )
            if system == "baseline":
                predict = lambda c: runner.predict_baseline(sf, c, oracle=False)  # noqa: E731
            elif system == "baseline_oracle":
                predict = lambda c: runner.predict_baseline(sf, c, oracle=True)  # noqa: E731
            elif system == "soc_fuzzy":
                predict = lambda c: runner.predict_soc_retrieval(sf, c, embedder=None)  # noqa: E731
            elif system == "soc_retrieval":
                if embedder is None:
                    from sponsorlens.soc.embeddings import FastEmbedder

                    embedder = FastEmbedder(cache_dir=settings.data_dir / "models")
                predict = lambda c, e=embedder: runner.predict_soc_retrieval(sf, c, embedder=e)  # noqa: E731
            elif system == "agent":
                predict = runner.make_agent_predictor(sf, settings)
            else:
                predict = runner.make_soc_agent_predictor(sf, settings)
            result = runner.run_system(system, subset, predict, confirm_cost=confirm)
            path = runner.save_result(result, args.results, meta)
            print(
                f"{system}: {result['n']} cases in {result['elapsed_s']}s, ${result['cost_usd']:.2f} -> {path.name}"
            )

    args.report.write_text(runner.build_report(cases, soc_cases, args.results), encoding="utf-8")
    print(f"wrote {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
