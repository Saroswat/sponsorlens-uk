"""The agent loop (manual Messages API loop with client-side tools).

A manual loop rather than the SDK's beta tool runner because we need to: cap steps, force a
final answer at the cap, validate + ground the final JSON and send corrections back, and
account tokens/cost per request. Model-specific notes (claude-sonnet-5-5 default):
- forced tool_choice ("any"/"tool") is rejected, so tools use auto + strict schemas;
- thinking is adaptive by default and cannot be disabled; depth is set via output_config.effort;
- the final answer is constrained with output_config.format (JSON schema of VerdictDraft);
- server-side refusal fallback is enabled with fallbacks="default".
"""

import json
import logging
import re
import time
from datetime import date
from typing import Any

from pydantic import BaseModel, ValidationError

from sponsorlens.agent.prompts import SYSTEM_PROMPT
from sponsorlens.agent.tools import TOOL_DEFINITIONS, ToolContext, run_tool
from sponsorlens.agent.verdict import Verdict, VerdictDraft, strict_json_schema

log = logging.getLogger(__name__)
metrics_log = logging.getLogger("sponsorlens.metrics")

DEFAULT_MAX_STEPS = 8
MAX_TOKENS = 16000
FALLBACK_BETA = "server-side-fallback-2026-07-01"
VERDICT_SCHEMA = strict_json_schema(VerdictDraft)

# USD per million tokens: (input, output, cache read, cache write). Estimates for logging only;
# a refusal fallback may be billed at another model's rates.
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}
DEFAULT_PRICE = PRICES["claude-sonnet-5-5"]

_URL = re.compile(r"https?://[^\s<>\"'()\[\]]+", re.IGNORECASE)


class AgentError(RuntimeError):
    """The agent could not produce a valid verdict."""


class AgentRefused(AgentError):
    """The model declined the request (stop_reason == 'refusal')."""


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    def add(self, u: Any) -> None:
        self.input_tokens += getattr(u, "input_tokens", 0) or 0
        self.output_tokens += getattr(u, "output_tokens", 0) or 0
        self.cache_read_input_tokens += getattr(u, "cache_read_input_tokens", 0) or 0
        self.cache_creation_input_tokens += getattr(u, "cache_creation_input_tokens", 0) or 0


class AgentRun(BaseModel):
    verdict: Verdict
    steps: int
    hit_step_limit: bool
    tool_calls: list[dict[str, Any]]
    usage: Usage
    cost_usd: float
    latency_s: float
    model: str


def extract_urls(text: str) -> list[str]:
    return [m.rstrip(".,;:!?)") for m in _URL.findall(text)]


def _cost(model: str, u: Usage) -> float:
    pin, pout, pread, pwrite = PRICES.get(model, DEFAULT_PRICE)
    return (
        u.input_tokens * pin
        + u.output_tokens * pout
        + u.cache_read_input_tokens * pread
        + u.cache_creation_input_tokens * pwrite
    ) / 1e6


def _text_of(response: Any) -> str:
    return "".join(b.text for b in response.content if getattr(b, "type", None) == "text").strip()


def _parse_verdict(text: str, ctx: ToolContext) -> tuple[VerdictDraft | None, str | None]:
    """Return (draft, None) or (None, feedback for the model)."""
    try:
        data = json.loads(text)
    except ValueError:
        return None, "Your reply was not valid JSON. Reply with the verdict JSON only."
    try:
        draft = VerdictDraft.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'verdict'}: {e['msg']}" for e in exc.errors()
        )
        return None, f"The verdict JSON was not valid: {problems}. Fix it and reply again."
    unknown = [
        s.organisation_name
        for s in draft.matched_sponsors
        if s.organisation_name not in ctx.seen_register_names
    ]
    if unknown:
        return None, (
            f"matched_sponsors contains names not returned by search_register: {unknown}. "
            "Use organisation_name exactly as returned, or search again."
        )
    bad_numbers = [
        c.company_number
        for c in draft.companies_house
        if c.company_number not in ctx.seen_company_numbers
    ]
    if bad_numbers:
        return None, (
            f"companies_house contains company numbers not returned by a Companies House tool: "
            f"{bad_numbers}. Only cite records you retrieved."
        )
    return draft, None


def run_agent(
    advert: str,
    *,
    ctx: ToolContext,
    client: Any,
    model: str,
    effort: str = "medium",
    max_steps: int = DEFAULT_MAX_STEPS,
) -> AgentRun:
    """Run the agent on advert text (or a URL) and return a validated, grounded Verdict."""
    started = time.perf_counter()
    ctx.allowed_urls.update(extract_urls(advert))
    if ctx.anthropic_client is None:
        ctx.anthropic_client = client
    if ctx.model is None:
        ctx.model = model
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": f"<advert>\n{advert.strip()}\n</advert>"}
    ]
    usage = Usage()
    tool_calls: list[dict[str, Any]] = []
    steps = 0
    hit_limit = False
    pending: list[dict[str, Any]] = []  # content for the next user message

    def request(final: bool) -> Any:
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": MAX_TOKENS,
            "system": SYSTEM_PROMPT,
            "tools": TOOL_DEFINITIONS,
            "messages": messages,
            "output_config": {
                "effort": effort,
                "format": {"type": "json_schema", "schema": VERDICT_SCHEMA},
            },
            "cache_control": {"type": "ephemeral"},
            "betas": [FALLBACK_BETA],
            "fallbacks": "default",
        }
        if final:
            kwargs["tool_choice"] = {"type": "none"}
        return client.beta.messages.create(**kwargs)

    while True:
        final = steps >= max_steps
        if pending:
            if final:
                hit_limit = True
                pending.append(
                    {
                        "type": "text",
                        "text": "Step limit reached. Give your verdict now from the evidence "
                        "gathered so far, lowering confidence where the search was incomplete.",
                    }
                )
            messages.append({"role": "user", "content": pending})
            pending = []
        response = request(final)
        steps += 1
        usage.add(response.usage)

        if response.stop_reason == "refusal":
            raise AgentRefused("The model declined to assess this advert.")
        if response.stop_reason == "max_tokens":
            raise AgentError("The model's reply was cut off (max_tokens).")
        messages.append({"role": "assistant", "content": response.content})

        if response.stop_reason == "pause_turn":
            continue
        if response.stop_reason == "tool_use" and not final:
            for block in response.content:
                if getattr(block, "type", None) != "tool_use":
                    continue
                content, is_error = run_tool(ctx, block.name, block.input)
                tool_calls.append({"name": block.name, "is_error": is_error})
                result: dict[str, Any] = {
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": content,
                }
                if is_error:
                    result["is_error"] = True
                pending.append(result)
            continue

        draft, feedback = _parse_verdict(_text_of(response), ctx)
        if draft is not None:
            break
        if final:
            raise AgentError(f"No valid verdict after the step limit: {feedback}")
        pending.append({"type": "text", "text": feedback})

    register_date = date.fromisoformat(ctx.register_date) if ctx.register_date else None
    for extra in ctx.extra_usage:  # e.g. the classify_soc model call
        usage.add(type("U", (), extra))
    verdict = Verdict.from_draft(
        draft,
        register_date=register_date,
        soc=ctx.soc_result,
        eligibility=ctx.eligibility_results,
    )
    run = AgentRun(
        verdict=verdict,
        steps=steps,
        hit_step_limit=hit_limit,
        tool_calls=tool_calls,
        usage=usage,
        cost_usd=round(_cost(model, usage), 6),
        latency_s=round(time.perf_counter() - started, 3),
        model=model,
    )
    metrics_log.info(
        json.dumps(
            {
                "event": "verdict",
                "verdict": verdict.verdict.value,
                "confidence": verdict.confidence,
                "steps": steps,
                "hit_step_limit": hit_limit,
                "tools": [c["name"] for c in tool_calls],
                "latency_s": run.latency_s,
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cache_read_input_tokens": usage.cache_read_input_tokens,
                "cost_usd": run.cost_usd,
                "model": model,
            }
        )
    )
    return run
