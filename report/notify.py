"""Side channels: a Slack message and a heartbeat ping for an uptime / cron monitor.

Both are best-effort. The email is the delivery that matters, so a Slack or monitor outage
is logged and reported in the run result but never fails the run or blocks the email.
Webhook and ping URLs are secrets (anyone holding one can post or ping), so they are never logged.
"""
from __future__ import annotations

import logging

import requests

from .metrics import WeeklyMetrics, fmt_change, fmt_value
from .summary import Summary

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Slack (incoming webhook)
# ---------------------------------------------------------------------------
def _esc(text: str) -> str:
    """Slack mrkdwn needs only &, < and > escaped."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_report_payload(m: WeeklyMetrics, summary: Summary, flags: list[str], files: list[str]) -> dict:
    cur, k, p = m.currency, m.kpis, m.period
    title = f"{m.store_name} · {p.cadence} report · {p.label}"
    fields = [f"*{k[x].label}*\n{fmt_value(k[x], cur)}  ({fmt_change(k[x])})"
              for x in ("revenue", "orders", "aov", "refund_rate")]
    blocks: list[dict] = [{"type": "header", "text": {"type": "plain_text", "text": title[:150]}}]
    if flags:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": ":warning: *Heads up*\n"
                       + "\n".join(f"• {_esc(f)}" for f in flags)}})
    blocks += [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*{_esc(summary.headline)}*\n"
                                     + "\n".join(f"• {_esc(b)}" for b in summary.bullets)}},
        {"type": "section", "fields": [{"type": "mrkdwn", "text": f} for f in fields]},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f"Changes are {p.vs_last}. Full report "
                                          f"(PDF + Excel) sent by email: {_esc(', '.join(files) or 'none')}."}]},
    ]
    fallback = ("Heads up: " if flags else "") + f"{title}: {summary.headline}"
    return {"text": fallback, "blocks": blocks}


def slack_alert_payload(store: str, period_label: str, cadence: str, source: str, reason: str,
                        detail: str, run_id: str) -> dict:
    text = (f":rotating_light: *{cadence} report NOT sent* for {_esc(store)} ({_esc(period_label)})\n"
            f"*Data source:* {_esc(source)}\n*Reason:* {_esc(reason)}\n*Detail:* `{_esc(detail or '-')}`\n"
            f"*Run ID:* `{_esc(run_id)}`\nNo report went out, so nobody gets numbers built on bad data.")
    return {"text": f"{cadence} report NOT sent: {source} failed ({period_label})",
            "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]}


def post_to_slack(webhook_url: str, payload: dict, *, timeout: float = 10.0, session=None) -> str:
    """Post to an incoming webhook. Returns a status string; never raises."""
    if not webhook_url:
        return ""
    http = session or requests
    try:
        resp = http.post(webhook_url, json=payload, timeout=timeout)
        if resp.status_code != 200:
            log.warning("Slack webhook returned HTTP %s", resp.status_code)
            return f"Slack FAILED (HTTP {resp.status_code})"
    except requests.RequestException as exc:
        log.warning("Slack webhook failed: %s", type(exc).__name__)
        return f"Slack FAILED ({type(exc).__name__})"
    log.info("Posted to Slack")
    return "posted to Slack"


# ---------------------------------------------------------------------------
# Heartbeat (dead-man's switch)
# ---------------------------------------------------------------------------
def heartbeat(url: str, ok: bool, message: str = "", *, timeout: float = 10.0, session=None) -> str:
    """Ping ``url`` on success or ``url/fail`` on failure (healthchecks.io-style). Never raises.

    The monitor alerts when a ping is a failure *or* when no ping arrives on schedule, which
    catches the case nothing inside the job can: the job never started at all.
    """
    if not url:
        return ""
    target = url.rstrip("/") + ("" if ok else "/fail")
    http = session or requests
    try:
        resp = http.post(target, data=message.encode("utf-8")[:10_000], timeout=timeout)
        if resp.status_code >= 400:
            log.warning("Heartbeat ping returned HTTP %s", resp.status_code)
            return f"heartbeat FAILED (HTTP {resp.status_code})"
    except requests.RequestException as exc:
        log.warning("Heartbeat ping failed: %s", type(exc).__name__)
        return f"heartbeat FAILED ({type(exc).__name__})"
    return "heartbeat sent" if ok else "heartbeat sent (fail)"
