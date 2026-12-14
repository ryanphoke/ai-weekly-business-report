"""AI-written executive summary, grounded in the computed numbers.

How grounding works:
  1. Claude only ever sees the fact sheet produced by ``metrics_to_facts`` -- never raw rows.
  2. The prompt tells it to use figures exactly as written there.
  3. After it answers, every number in the text is checked against the numbers in the fact
     sheet. If any number can't be traced back, Claude gets one retry with the offending
     numbers named; if it still fails, the report falls back to a deterministic summary.
So a figure in the summary is either in the fact sheet or the summary isn't used.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass

from .metrics import WeeklyMetrics, fmt_change, fmt_money, fmt_value, metrics_to_facts

log = logging.getLogger(__name__)

SYSTEM_PROMPT_TEMPLATE = """You write the executive summary at the top of a small online store's {cadence} \
business report. Readers are the owner and managers; they read it {when} in about \
twenty seconds.

You receive a JSON fact sheet with every number computed for the {noun}. It is the only source \
of truth: do not estimate, extrapolate, or compute new numbers (no new sums, differences, \
ratios or percentages), and do not speculate about causes the data doesn't show. When you cite \
a number, copy it exactly as it appears in the fact sheet, including its currency symbol; \
percentages may be rounded to whole numbers. Don't abbreviate amounts ("$48k"). Let words carry \
the direction: after "fell", "dropped", "rose" or "grew" write the number without its +/- sign \
("fell $7,152 (17.1%)", not "fell -$7,152 (-17.1%)"); keep the sign only in a bare parenthetical \
like "Packs (+55.6%)".

"Driven by" statements must point at categories, products, markets or days whose figures in the \
fact sheet actually show the movement.

Format, plain text with no markdown headings or bold:
Line 1: one headline sentence on revenue and its change vs. last {noun}, naming the main driver.
Then 3 bullet lines starting with "- ": what else moved (orders, average order value, customers), \
the standout product or category, and one thing worth watching (a decline, refund rate, or a \
weak market). Each bullet is one sentence."""


def system_prompt(period) -> str:
    when = "on the 1st of the month" if period.kind == "month" else "on Monday morning"
    return SYSTEM_PROMPT_TEMPLATE.format(cadence=period.cadence.lower(), when=when, noun=period.noun)


SYSTEM_PROMPT = SYSTEM_PROMPT_TEMPLATE.format(cadence="weekly", when="on Monday morning", noun="week")

NUMBER_RE = re.compile(r"(?<![A-Za-z])[-+]?(?:C\$|[$€£])?\d[\d,]*(?:\.\d+)?%?")


@dataclass
class Summary:
    headline: str
    bullets: list[str]
    source: str  # "ai" or "fallback"
    note: str = ""

    @property
    def text(self) -> str:
        return "\n".join([self.headline, *[f"- {b}" for b in self.bullets]])


# ---------------------------------------------------------------------------
# Grounding check
# ---------------------------------------------------------------------------
def _to_float(token: str) -> float | None:
    t = token.strip()
    neg = t.startswith("-")
    t = t.lstrip("+-").replace("C$", "").strip("$€£%").replace(",", "")
    try:
        v = float(t)
    except ValueError:
        return None
    return -v if neg else v


def _decimals(token: str) -> int:
    t = token.rstrip("%")
    return len(t.split(".")[1]) if "." in t else 0


def allowed_numbers(facts: dict) -> set[float]:
    text = json.dumps(facts, ensure_ascii=False)
    out: set[float] = set()
    for tok in NUMBER_RE.findall(text):
        v = _to_float(tok)
        if v is not None:
            out.add(abs(v))
    return out


def ungrounded_numbers(summary_text: str, facts: dict) -> list[str]:
    """Numbers in the summary that can't be traced to the fact sheet (rounding allowed)."""
    allowed = allowed_numbers(facts)
    bad = []
    for tok in NUMBER_RE.findall(summary_text):
        v = _to_float(tok)
        if v is None:
            continue
        v, d = abs(v), _decimals(tok)
        if not any(abs(round(a, d) - v) < 1e-9 for a in allowed):
            bad.append(tok)
    return bad


def _parse(text: str) -> tuple[str, list[str]]:
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    if not lines:
        raise ValueError("empty summary")
    bullets = [ln.lstrip("-•* ").strip() for ln in lines[1:]]
    return lines[0].lstrip("#* ").strip(), bullets


# ---------------------------------------------------------------------------
# Deterministic fallback (used when the API is unavailable or the AI text fails grounding)
# ---------------------------------------------------------------------------
def fallback_summary(m: WeeklyMetrics, note: str) -> Summary:
    cur, k = m.currency, m.kpis
    rev = k["revenue"]
    ch = rev.change_pct
    direction = "flat" if ch is None or abs(ch) < 0.05 else ("up" if ch > 0 else "down")
    cats = m.categories
    if direction == "down":
        driver = cats.sort_values("change").iloc[0]
    else:
        driver = cats.sort_values("change", ascending=False).iloc[0]
    n = m.period.noun
    headline = (f"Revenue was {fmt_value(rev, cur)} this {n}, {direction} {fmt_change(rev).lstrip('+-')} "
                f"vs. last {n} ({fmt_value(rev, cur, 'previous')}); the biggest mover was {driver['category']} "
                f"({fmt_money(driver['change'], cur)}).")
    top = m.top_products.iloc[0]
    bullets = [
        f"Orders: {fmt_value(k['orders'], cur)} ({fmt_change(k['orders'])}); average order value "
        f"{fmt_value(k['aov'], cur)} ({fmt_change(k['aov'])}); new customers {fmt_value(k['new_customers'], cur)}.",
        f"Top product: {top['product']} with {fmt_money(top['revenue'], cur)} from {int(top['units'])} units.",
        f"Refund rate was {fmt_value(k['refund_rate'], cur)} ({fmt_change(k['refund_rate'])}).",
    ]
    return Summary(headline, bullets, source="fallback", note=note)


# ---------------------------------------------------------------------------
# Claude
# ---------------------------------------------------------------------------
def _ask_claude(client, model: str, messages: list[dict], system: str = SYSTEM_PROMPT) -> str:
    response = client.beta.messages.create(
        model=model,
        max_tokens=4000,
        system=system,
        output_config={"effort": "medium"},
        # If a safety classifier ever declines, the API re-runs the request on a fallback model.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=messages,
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("model declined the request")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("summary was cut off at max_tokens")
    return "".join(b.text for b in response.content if b.type == "text").strip()


def generate_summary(m: WeeklyMetrics, model: str, enabled: bool = True, client=None) -> Summary:
    if not enabled:
        return fallback_summary(m, "AI summary disabled by configuration.")

    import anthropic

    facts = metrics_to_facts(m)
    try:
        client = client or anthropic.Anthropic()
        system = system_prompt(m.period)
        messages = [{"role": "user", "content": f"{m.period.cadence} fact sheet:\n"
                     + json.dumps(facts, indent=2, ensure_ascii=False) + "\n\nWrite the summary."}]
        for attempt in (1, 2):
            text = _ask_claude(client, model, messages, system)
            bad = ungrounded_numbers(text, facts)
            if not bad:
                headline, bullets = _parse(text)
                return Summary(headline, bullets, source="ai")
            log.warning("AI summary attempt %d had ungrounded numbers: %s", attempt, bad)
            messages += [
                {"role": "assistant", "content": text},
                {"role": "user", "content": "These numbers don't appear in the fact sheet: " + ", ".join(bad)
                 + ". Rewrite the summary using only figures copied from the fact sheet."},
            ]
        return fallback_summary(m, "AI summary failed the number-grounding check; automated summary used.")
    except anthropic.AuthenticationError:
        log.warning("Claude API: authentication failed")
        return fallback_summary(m, "AI summary unavailable (Claude API authentication failed).")
    except anthropic.RateLimitError:
        log.warning("Claude API: rate limited after retries")
        return fallback_summary(m, "AI summary unavailable (Claude API rate limit).")
    except anthropic.APIStatusError as exc:
        log.warning("Claude API error %s: %s", exc.status_code, exc.message)
        return fallback_summary(m, f"AI summary unavailable (Claude API error {exc.status_code}).")
    except anthropic.APIConnectionError:
        log.warning("Claude API: connection error")
        return fallback_summary(m, "AI summary unavailable (could not reach the Claude API).")
    except (anthropic.AnthropicError, RuntimeError, ValueError, TypeError) as exc:
        # e.g. no credentials configured, a refusal, or an unparseable answer
        log.warning("AI summary skipped: %s", exc)
        return fallback_summary(m, "AI summary unavailable; automated summary used.")
