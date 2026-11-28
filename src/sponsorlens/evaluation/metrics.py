"""Scoring for eval runs. Pure functions over plain dicts so they're easy to test."""

from collections import Counter, defaultdict
from typing import Any

CALIBRATION_BINS = 5


def _names(xs: list[str]) -> set[str]:
    return {" ".join(x.split()).casefold() for x in xs}


def score_sponsor_runs(
    cases: list[dict[str, Any]], preds: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """cases: rows of evals/cases.jsonl; preds: id -> {verdict, confidence, sponsors, error?}."""
    n = strict = lenient = 0
    tp = fp = fn = 0
    errors = 0
    by_cat: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])  # n, strict, lenient
    confusion: Counter[tuple[str, str]] = Counter()
    calib: list[tuple[float, int]] = []
    for c in cases:
        p = preds.get(c["id"])
        if p is None:
            continue
        n += 1
        cat = by_cat[c["category"]]
        cat[0] += 1
        if p.get("error"):
            errors += 1
            confusion[(c["expected_verdict"], "error")] += 1
            fn += len(c["expected_sponsors"])
            calib.append((0.0, 0))
            continue
        is_strict = p["verdict"] == c["expected_verdict"]
        is_lenient = p["verdict"] in c["acceptable_verdicts"]
        strict += is_strict
        lenient += is_lenient
        cat[1] += is_strict
        cat[2] += is_lenient
        confusion[(c["expected_verdict"], p["verdict"])] += 1
        exp, got = _names(c["expected_sponsors"]), _names(p.get("sponsors", []))
        tp += len(exp & got)
        fp += len(got - exp)
        fn += len(exp - got)
        calib.append((float(p.get("confidence", 0.0)), int(is_lenient)))

    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    return {
        "n": n,
        "errors": errors,
        "verdict_accuracy": strict / n if n else None,
        "verdict_accuracy_lenient": lenient / n if n else None,
        "match_precision": precision,
        "match_recall": recall,
        "match_f1": (2 * precision * recall / (precision + recall))
        if precision and recall
        else None,
        "by_category": {
            k: {"n": v[0], "strict": v[1] / v[0], "lenient": v[2] / v[0]}
            for k, v in sorted(by_cat.items())
        },
        "confusion": {f"{e} -> {g}": k for (e, g), k in sorted(confusion.items())},
        **calibration(calib),
    }


def calibration(pairs: list[tuple[float, int]], bins: int = CALIBRATION_BINS) -> dict[str, Any]:
    """Brier score, expected calibration error and a reliability table for (confidence, correct)."""
    if not pairs:
        return {"brier": None, "ece": None, "reliability": []}
    brier = sum((c - y) ** 2 for c, y in pairs) / len(pairs)
    table = []
    ece = 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        members = [(c, y) for c, y in pairs if lo <= c < hi or (b == bins - 1 and c == 1.0)]
        if not members:
            continue
        conf = sum(c for c, _ in members) / len(members)
        acc = sum(y for _, y in members) / len(members)
        ece += len(members) / len(pairs) * abs(conf - acc)
        table.append(
            {
                "bin": f"{lo:.1f}-{hi:.1f}",
                "n": len(members),
                "mean_confidence": conf,
                "accuracy": acc,
            }
        )
    return {"brier": brier, "ece": ece, "reliability": table}


def score_soc_runs(cases: list[dict[str, Any]], preds: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """preds: id -> {codes: [..ranked..], eligibility_status?, expected_eligibility_status?}."""
    n = top1 = top3 = 0
    vague = [0, 0, 0]
    cascot_n = cascot1 = cascot3 = 0
    elig_n = elig_ok = 0
    for c in cases:
        p = preds.get(c["id"])
        if p is None:
            continue
        codes = p.get("codes") or []
        n += 1
        hit1 = bool(codes) and codes[0] in c["expected_codes"]
        hit3 = any(x in c["expected_codes"] for x in codes[:3])
        top1 += hit1
        top3 += hit3
        if c.get("vague_title"):
            vague[0] += 1
            vague[1] += hit1
            vague[2] += hit3
        if c.get("cascot_code"):
            cascot_n += 1
            cascot1 += bool(codes) and codes[0] == c["cascot_code"]
            cascot3 += c["cascot_code"] in codes[:3]
        if p.get("expected_eligibility_status") is not None:
            elig_n += 1
            elig_ok += p.get("eligibility_status") == p["expected_eligibility_status"]
    return {
        "n": n,
        "top1": top1 / n if n else None,
        "top3": top3 / n if n else None,
        "vague_n": vague[0],
        "vague_top1": vague[1] / vague[0] if vague[0] else None,
        "vague_top3": vague[2] / vague[0] if vague[0] else None,
        "cascot_n": cascot_n,
        "cascot_top1": cascot1 / cascot_n if cascot_n else None,
        "cascot_top3": cascot3 / cascot_n if cascot_n else None,
        "eligibility_n": elig_n,
        "eligibility_accuracy": elig_ok / elig_n if elig_n else None,
    }
