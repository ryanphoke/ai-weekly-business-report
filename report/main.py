"""Pipeline entry point: data -> checks -> metrics -> charts -> AI summary -> PDF/Excel -> email.

    python -m report.main                          # last full Mon-Sun week, dry run (no email)
    python -m report.main --week-ending 2026-11-29 # a specific week
    python -m report.main --period month           # last full calendar month
    python -m report.main --month 2026-11          # a specific month
    python -m report.main --send                   # actually email via SES (and Slack, if configured)
    python -m report.main --simulate-failure fx    # demo the alert path

If a data source fails or returns data that can't be trusted, the run sends an alert
email instead of a report and exits with status 1.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import uuid
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from pathlib import Path

from .charts import build_charts
from .config import Config
from .data_sources import (DataSourceError, ReportPeriod, convert_to_base, fetch_fx_rates, load_sales,
                           load_sales_csv, load_sales_sheet)
from .emailer import build_alert_email, build_report_email, deliver
from .excel_report import build_excel
from .metrics import compute_metrics
from .notify import heartbeat, post_to_slack, slack_alert_payload, slack_report_payload
from .pdf_report import build_pdf
from .summary import generate_summary
from .thresholds import check_thresholds

log = logging.getLogger("weekly_report")


@dataclass
class RunResult:
    ok: bool
    run_id: str
    period: str
    period_slug: str = ""
    files: dict[str, str] = field(default_factory=dict)
    email: str = ""
    slack: str = ""
    heartbeat: str = ""
    summary_source: str = ""
    flags: list[str] = field(default_factory=list)
    error: str = ""

    def as_dict(self) -> dict:
        return self.__dict__.copy()


SOURCE_NAMES = {"sqlite": "sales database", "csv": "sales CSV", "sheets": "Google Sheet"}


def load_orders(cfg: Config, period: ReportPeriod):
    """Order lines from whichever source is configured (SALES_SOURCE)."""
    if cfg.sales_source == "csv":
        return load_sales_csv(cfg.csv_path, period)
    if cfg.sales_source == "sheets":
        return load_sales_sheet(cfg.sheet_id, cfg.sheet_tab, period, cfg.google_credentials_file or None)
    return load_sales(cfg.db_path, period)


def check_data_quality(lines, period: ReportPeriod, min_orders: int, source: str = "sales database") -> None:
    """Refuse to report on data that is obviously incomplete."""
    n = period.noun
    cur = lines[(lines["order_date"] >= period.start) & (lines["order_date"] <= period.end)]
    prev = lines[(lines["order_date"] >= period.prev_start) & (lines["order_date"] <= period.prev_end)]
    n_cur, n_prev = cur["order_id"].nunique(), prev["order_id"].nunique()
    if n_cur < min_orders:
        raise DataSourceError(source, f"only {n_cur} orders found for the report {n}",
                              "the nightly sync may not have run")
    if n_prev == 0:
        raise DataSourceError(source, f"no orders found for the comparison {n}",
                              f"changes vs. last {n} can't be computed")
    last_day = cur["order_date"].max()
    if last_day < period.end:
        raise DataSourceError(source, "data is stale",
                              f"latest order is from {last_day}, report {n} ends {period.end}")
    days_with_orders = set(cur["order_date"].unique())
    missing = [d for d in period.days if d not in days_with_orders]
    if missing:
        shown = ", ".join(str(d) for d in missing[:10]) + (f" (+{len(missing) - 10} more)" if len(missing) > 10 else "")
        raise DataSourceError(source, f"days with zero orders in the report {n}", shown)


def write_run_record(cfg: Config, result: RunResult) -> Path:
    """``output/last_run.json``: lets the scheduler (GitHub Actions) see what was delivered for which period."""
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.output_dir / "last_run.json"
    record = {k: v for k, v in result.as_dict().items() if k != "files"}
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return path


def run(cfg: Config, period: ReportPeriod, run_id: str | None = None) -> RunResult:
    """Build and deliver one report. Pings the heartbeat URL (if set) with the outcome, even on a crash."""
    run_id = run_id or f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
    try:
        result = _run(cfg, period, run_id)
    except Exception as exc:
        heartbeat(cfg.heartbeat_url, ok=False, message=f"run {run_id} crashed: {type(exc).__name__}: {exc}")
        raise
    result.heartbeat = heartbeat(cfg.heartbeat_url, ok=result.ok,
                                 message=f"run {run_id} {period.slug}: " + (result.email if result.ok else result.error))
    write_run_record(cfg, result)
    return result


def _run(cfg: Config, period: ReportPeriod, run_id: str) -> RunResult:
    out_dir = cfg.output_dir / period.slug
    out_dir.mkdir(parents=True, exist_ok=True)
    result = RunResult(ok=False, run_id=run_id, period=period.label, period_slug=period.slug)
    source = SOURCE_NAMES[cfg.sales_source]
    log.info("Run %s: building %s report for %s from the %s", run_id, period.cadence.lower(), period.label, source)

    try:
        # 1. Data sources -- any problem here becomes an alert, never a half-built report.
        lines = load_orders(cfg, period)
        check_data_quality(lines, period, cfg.min_orders_per_week, source)
        log.info("Loaded %d order lines from the %s", len(lines), source)
        fx = fetch_fx_rates(cfg.fx_api_url, cfg.report_currency, sorted(lines["currency"].unique()), period,
                            timeout=cfg.fx_timeout_s)
        log.info("Fetched exchange rates for %s", ", ".join(fx.columns) or "-")
        lines = convert_to_base(lines, fx, cfg.report_currency)
    except DataSourceError as exc:
        log.error("Data source failure: %s", exc)
        result.error = str(exc)
        alert = build_alert_email(cfg.store_name, period.label, exc.source, exc.reason, exc.detail, run_id,
                                  cfg.email_from, cfg.alert_to, cadence=period.cadence)
        try:
            result.email = "alert " + deliver(alert, enabled=cfg.email_enabled, region=cfg.aws_region,
                                              out_dir=out_dir, stem="alert_email")
        except Exception as send_exc:  # the alert itself failed: make sure the scheduler sees a failure
            log.exception("Could not send the alert email")
            result.email = f"alert FAILED: {send_exc}"
        result.files["alert_preview"] = str(out_dir / "alert_email_preview.html")
        if cfg.email_enabled:  # Slack follows the email switch, so dry runs never post
            result.slack = post_to_slack(cfg.slack_webhook_url, slack_alert_payload(
                cfg.store_name, period.label, period.cadence, exc.source, exc.reason, exc.detail, run_id))
        return result

    # 2. Numbers, charts, narrative
    m = compute_metrics(lines, fx, period, cfg.store_name, cfg.report_currency)
    charts = build_charts(m, out_dir)
    summary = generate_summary(m, cfg.anthropic_model, enabled=cfg.ai_summary_enabled)
    result.summary_source = summary.source
    log.info("Summary (%s): %s", summary.source, summary.headline)
    result.flags = check_thresholds(m, cfg.alert_revenue_drop_pct, cfg.alert_orders_drop_pct,
                                    cfg.alert_refund_rate_max)
    for f in result.flags:
        log.warning("Threshold crossed: %s", f)

    # 3. Report files
    stem = period.file_stem
    attachments: list[Path] = []
    if cfg.make_pdf:
        attachments.append(build_pdf(m, summary, charts, out_dir / f"{stem}.pdf", flags=result.flags))
    if cfg.make_excel:
        attachments.append(build_excel(m, summary, charts, lines, out_dir / f"{stem}.xlsx"))
    result.files.update({p.suffix.lstrip("."): str(p) for p in attachments})
    result.files["charts"] = str(out_dir)

    # 4. Email
    email = build_report_email(m, summary, cfg.email_from, cfg.email_to, charts["daily"], attachments,
                               flags=result.flags)
    result.email = deliver(email, enabled=cfg.email_enabled, region=cfg.aws_region, out_dir=out_dir,
                           stem="report_email")
    result.files["email_preview"] = str(out_dir / "report_email_preview.html")
    result.ok = True

    # 5. Slack (best effort: the email has already gone out)
    payload = slack_report_payload(m, summary, result.flags, [p.name for p in attachments])
    (out_dir / "slack_message.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    if cfg.email_enabled:
        result.slack = post_to_slack(cfg.slack_webhook_url, payload)
    log.info("Run %s finished: %s", run_id, result.email)
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build (and optionally email) the weekly or monthly business report.")
    ap.add_argument("--period", choices=["week", "month"], help="report on the last full week or month "
                    "(default: REPORT_PERIOD, else week)")
    ap.add_argument("--week-ending", type=date.fromisoformat, help="Sunday that ends the report week")
    ap.add_argument("--month", type=ReportPeriod.parse_month, help="calendar month to report on, e.g. 2026-11")
    ap.add_argument("--send", action="store_true", help="send email via SES (overrides EMAIL_ENABLED)")
    ap.add_argument("--no-ai", action="store_true", help="skip the Claude summary; use the automated one")
    ap.add_argument("--output-dir", type=Path)
    ap.add_argument("--simulate-failure", choices=["fx", "db", "stale"],
                    help="demo the alert path: fx = exchange-rate API down, db = database missing, "
                         "stale = report on a week the database doesn't cover yet")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    cfg = Config()
    if args.send:
        cfg.email_enabled = True
    if args.no_ai:
        cfg.ai_summary_enabled = False
    if args.output_dir:
        cfg.output_dir = args.output_dir
    if args.week_ending and args.month:
        ap.error("use --week-ending or --month, not both")
    if args.month:
        period = args.month
    elif args.week_ending:
        period = ReportPeriod.ending(args.week_ending)
    else:
        period = ReportPeriod.latest(args.period or cfg.period_kind)
    if args.simulate_failure == "fx":
        cfg = replace(cfg, fx_api_url="http://127.0.0.1:9/unreachable", fx_timeout_s=3)
    elif args.simulate_failure == "db":
        cfg = replace(cfg, db_path=cfg.db_path.with_name("missing.db"))
    elif args.simulate_failure == "stale":  # the period after this one: the data can't cover it yet
        nxt = period.end + timedelta(days=1)
        period = (ReportPeriod.month(nxt.year, nxt.month) if period.kind == "month"
                  else ReportPeriod.ending(period.end + timedelta(days=7)))

    result = run(cfg, period)
    print()
    for k, v in result.as_dict().items():
        if isinstance(v, dict):
            for fk, fv in v.items():
                print(f"  {'file:' + fk:16} {fv}")
        elif isinstance(v, list):
            for item in v:
                print(f"  {'flag':16} {item}")
        elif v:
            print(f"  {k:16} {v}")
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
