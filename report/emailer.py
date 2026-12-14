"""Compose and send the report email and the failure alert via Amazon SES.

With ``EMAIL_ENABLED=false`` (the default for local runs) nothing is sent: the exact
MIME message is written to ``output/*.eml`` and a browser-viewable ``*_preview.html``,
so you can inspect what would have landed in the inbox.
"""
from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate, make_msgid
from pathlib import Path

from .metrics import Kpi, WeeklyMetrics, fmt_change, fmt_value
from .summary import Summary

log = logging.getLogger(__name__)

FONT = "-apple-system,'Segoe UI',Helvetica,Arial,sans-serif"


@dataclass
class OutgoingEmail:
    subject: str
    message: EmailMessage
    preview_html: str  # same HTML, with images pointing at local files instead of cid: links


# ---------------------------------------------------------------------------
# Report email
# ---------------------------------------------------------------------------
def _delta(k: Kpi) -> str:
    change = k.change_pts if k.fmt == "pct" else k.change_pct
    if change is None or abs(change) < 0.05:
        return f'<span style="color:#666666">● {fmt_change(k)}</span>'
    up = change > 0
    color = "#006c10" if up == k.higher_is_better else "#c22f30"
    return f'<span style="color:{color}">{"▲" if up else "▼"} {fmt_change(k)}</span>'


def _kpi_cell(k: Kpi, cur: str, vs: str = "vs last wk") -> str:
    return (f'<td width="25%" style="padding:12px 10px;border:1px solid #e7e7e7;vertical-align:top;">'
            f'<div style="font-size:11px;color:#666666;text-transform:uppercase;letter-spacing:.3px">{html.escape(k.label)}</div>'
            f'<div style="font-size:20px;font-weight:700;color:#191919;margin:4px 0 2px">{fmt_value(k, cur)}</div>'
            f'<div style="font-size:12px">{_delta(k)} <span style="color:#666666">{vs}</span></div></td>')


def _flags_html(flags: list[str]) -> str:
    if not flags:
        return ""
    items = "".join(f'<li style="margin:0 0 4px">{html.escape(f)}</li>' for f in flags)
    return f"""<tr><td style="padding:18px 28px 0;">
    <div style="background:#fdf3f3;border-left:3px solid #dc3c3d;padding:12px 16px;">
      <div style="font-size:11px;font-weight:700;color:#c22f30;letter-spacing:.3px;text-transform:uppercase">Heads up · alert thresholds crossed</div>
      <ul style="font-size:14px;line-height:1.5;color:#191919;margin:6px 0 0;padding-left:18px">{items}</ul>
    </div>
  </td></tr>"""


def report_html(m: WeeklyMetrics, summary: Summary, chart_src: str, attachments: list[str],
                flags: list[str] | None = None) -> str:
    cur, k, p = m.currency, m.kpis, m.period
    bullets = "".join(f'<li style="margin:0 0 6px">{html.escape(b)}</li>' for b in summary.bullets)
    tag = (f"AI summary · written by Claude from this {p.noun}'s numbers" if summary.source == "ai"
           else f"Automated summary · {html.escape(summary.note)}")
    row1 = "".join(_kpi_cell(k[x], cur, p.vs_last_short) for x in ("revenue", "orders", "aov", "new_customers"))
    top = m.top_products.head(3)
    top_rows = "".join(
        f'<tr><td style="padding:6px 0;border-bottom:1px solid #e7e7e7;color:#191919">{i + 1}. {html.escape(r["product"])}</td>'
        f'<td align="right" style="padding:6px 0;border-bottom:1px solid #e7e7e7;color:#191919">'
        f'{fmt_value(Kpi("", "", r["revenue"], 0, "money"), cur)}</td></tr>'
        for i, r in top.iterrows())
    files = ", ".join(attachments) if attachments else "none"
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(m.store_name)} {p.cadence.lower()} report</title></head>
<body style="margin:0;padding:0;background:#f4f4f4;font-family:{FONT};">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f4;padding:24px 0;">
<tr><td align="center">
<table role="presentation" width="640" cellpadding="0" cellspacing="0" style="max-width:640px;width:100%;background:#ffffff;border-radius:8px;overflow:hidden;">
  <tr><td style="background:#0e3d7e;padding:22px 28px;color:#ffffff;">
    <div style="font-size:13px;color:#cce3fd">{html.escape(m.store_name)}</div>
    <div style="font-size:22px;font-weight:700;margin-top:2px">{p.cadence} Business Report</div>
    <div style="font-size:13px;color:#cce3fd;margin-top:4px">{p.heading}</div>
  </td></tr>{_flags_html(flags or [])}
  <tr><td style="padding:22px 28px 6px;">
    <div style="background:#f4f8fd;border-left:3px solid #257de0;padding:14px 16px;">
      <div style="font-size:11px;font-weight:700;color:#257de0;letter-spacing:.3px;text-transform:uppercase">{tag}</div>
      <p style="font-size:16px;line-height:1.45;font-weight:700;color:#191919;margin:8px 0 10px">{html.escape(summary.headline)}</p>
      <ul style="font-size:14px;line-height:1.5;color:#191919;margin:0;padding-left:18px">{bullets}</ul>
    </div>
  </td></tr>
  <tr><td style="padding:14px 28px 4px;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;"><tr>{row1}</tr></table>
  </td></tr>
  <tr><td style="padding:14px 28px 0;">
    <img src="{chart_src}" width="584" alt="Daily revenue this {p.noun} vs. last {p.noun}" style="display:block;width:100%;max-width:584px;height:auto;border:0;">
  </td></tr>
  <tr><td style="padding:14px 28px 4px;">
    <div style="font-size:14px;font-weight:700;color:#191919;margin-bottom:4px">Top products</div>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="font-size:14px;border-collapse:collapse;">{top_rows}</table>
  </td></tr>
  <tr><td style="padding:18px 28px 24px;font-size:13px;color:#666666;line-height:1.5;">
    The full report is attached: <b style="color:#191919">{html.escape(files)}</b>.<br>
    Revenue counts completed orders, converted to {cur} at daily ECB reference rates.<br>
    {p.schedule_note}
  </td></tr>
</table>
</td></tr></table>
</body></html>"""


def report_text(m: WeeklyMetrics, summary: Summary, flags: list[str] | None = None) -> str:
    cur, p = m.currency, m.period
    lines = [f"{m.store_name} - {p.cadence} Business Report", p.heading, ""]
    if flags:
        lines += ["HEADS UP (alert thresholds crossed):", *[f"  * {f}" for f in flags], ""]
    lines += [summary.text, ""]
    for key in ("revenue", "orders", "aov", "new_customers", "refund_rate"):
        k = m.kpis[key]
        lines.append(f"{k.label}: {fmt_value(k, cur)} ({fmt_change(k)} {p.vs_last})")
    lines += ["", "The full report (PDF and Excel) is attached."]
    return "\n".join(lines)


def build_report_email(m: WeeklyMetrics, summary: Summary, sender: str, recipients: list[str],
                       chart_path: Path, attachments: list[Path], flags: list[str] | None = None) -> OutgoingEmail:
    rev, p = m.kpis["revenue"], m.period
    subject = (("[Heads up] " if flags else "") + f"{p.cadence} report {p.label}: revenue "
               f"{fmt_value(rev, m.currency)} ({fmt_change(rev)} {p.vs_last.replace('vs.', 'vs')})")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, sender or "reports@example.com", ", ".join(recipients)
    msg["Date"] = formatdate(localtime=True)
    cid = make_msgid(domain="weekly-report")
    names = [p.name for p in attachments]
    msg.set_content(report_text(m, summary, flags))
    msg.add_alternative(report_html(m, summary, f"cid:{cid[1:-1]}", names, flags), subtype="html")
    msg.get_payload()[1].add_related(chart_path.read_bytes(), maintype="image", subtype="png", cid=cid,
                                     filename=chart_path.name)
    for p in attachments:
        if p.suffix == ".pdf":
            maintype, subtype = "application", "pdf"
        else:
            maintype, subtype = "application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        msg.add_attachment(p.read_bytes(), maintype=maintype, subtype=subtype, filename=p.name)
    preview = report_html(m, summary, chart_path.name, names, flags)
    return OutgoingEmail(subject, msg, preview)


# ---------------------------------------------------------------------------
# Failure alert
# ---------------------------------------------------------------------------
def build_alert_email(store: str, period_label: str, source: str, reason: str, detail: str, run_id: str,
                      sender: str, recipients: list[str], when: datetime | None = None,
                      cadence: str = "Weekly") -> OutgoingEmail:
    when = when or datetime.now()
    subject = f"[ALERT] {cadence} report NOT sent: {source} failed ({period_label})"
    text = (f"The {cadence.lower()} business report for {store} ({period_label}) was not generated.\n\n"
            f"Failed data source: {source}\nReason: {reason}\nDetail: {detail or '-'}\n"
            f"Run ID: {run_id}\nTime: {when:%Y-%m-%d %H:%M:%S}\n\n"
            "No report was sent, so nobody receives numbers built on missing or partial data.\n"
            "Fix the source and re-run the job (see the README's 'Re-running a week' section).")
    esc = html.escape
    body = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{cadence} report alert</title></head><body style="margin:0;padding:24px;background:#f4f4f4;font-family:{FONT};">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;background:#ffffff;border-radius:8px;border-top:4px solid #dc3c3d;">
<tr><td style="padding:22px 26px;">
  <div style="font-size:12px;font-weight:700;color:#c22f30;text-transform:uppercase;letter-spacing:.3px">⚠ Report not sent</div>
  <div style="font-size:20px;font-weight:700;color:#191919;margin:6px 0 12px">{esc(store)}: {cadence.lower()} report for {esc(period_label)} was held back</div>
  <table role="presentation" cellpadding="0" cellspacing="0" style="font-size:14px;color:#191919;line-height:1.6">
    <tr><td style="color:#666666;padding-right:14px;white-space:nowrap">Data source</td><td><b>{esc(source)}</b></td></tr>
    <tr><td style="color:#666666;padding-right:14px">Reason</td><td>{esc(reason)}</td></tr>
    <tr><td style="color:#666666;padding-right:14px">Detail</td><td style="font-family:Consolas,monospace;font-size:12px;word-break:break-all">{esc(detail or '-')}</td></tr>
    <tr><td style="color:#666666;padding-right:14px">Run ID</td><td style="font-family:Consolas,monospace;font-size:12px">{esc(run_id)}</td></tr>
    <tr><td style="color:#666666;padding-right:14px">Time</td><td>{when:%Y-%m-%d %H:%M:%S}</td></tr>
  </table>
  <p style="font-size:14px;color:#191919;line-height:1.5;margin:16px 0 0">No report was sent, so nobody receives numbers built on
  missing or partial data. Fix the source and re-run the job.</p>
</td></tr></table></body></html>"""
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, sender or "reports@example.com", ", ".join(recipients)
    msg["Date"] = formatdate(localtime=True)
    msg["X-Priority"] = "1"
    msg.set_content(text)
    msg.add_alternative(body, subtype="html")
    return OutgoingEmail(subject, msg, body)


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------
def deliver(email: OutgoingEmail, *, enabled: bool, region: str, out_dir: Path, stem: str) -> str:
    """Send through SES, or (when disabled) save .eml + preview HTML. Returns a status string."""
    out_dir.mkdir(parents=True, exist_ok=True)
    raw = email.message.as_bytes(policy=SMTP)  # CRLF line endings, as SES expects
    (out_dir / f"{stem}.eml").write_bytes(raw)
    (out_dir / f"{stem}_preview.html").write_text(email.preview_html, encoding="utf-8")
    if not enabled:
        log.info("Email disabled: saved %s.eml and %s_preview.html in %s", stem, stem, out_dir)
        return "saved (email disabled)"

    import boto3  # imported lazily so local dry runs don't need AWS libraries configured

    to = [a.strip() for a in email.message["To"].split(",") if a.strip()]
    if not to or not email.message["From"] or "example.com" in email.message["From"]:
        raise ValueError("REPORT_FROM_EMAIL and REPORT_TO_EMAILS must be set to SES-verified addresses")
    ses = boto3.client("sesv2", region_name=region)
    resp = ses.send_email(
        FromEmailAddress=email.message["From"],
        Destination={"ToAddresses": to},
        Content={"Raw": {"Data": raw}},
    )
    # recipient count only: logs may be public (e.g. GitHub Actions on a public repo)
    log.info("SES accepted message %s for %d recipient(s)", resp.get("MessageId"), len(to))
    return f"sent via SES ({resp.get('MessageId')})"
