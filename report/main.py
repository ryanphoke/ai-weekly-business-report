"""Pipeline entry point: data -> checks -> metrics -> charts -> AI summary -> PDF/Excel -> email.

    python -m report.main                          # last full Mon-Sun week, dry run (no email)
    python -m report.main --week-ending 2026-11-29 # a specific week
    python -m report.main --send                   # actually email via SES
    python -m report.main --simulate-failure fx    # demo the alert path

If a data source fails or returns data that can't be trusted, the run sends an alert
email instead of a report and exits with status 1.
"""
from __future__ import annotations

import argparse
import logging
import sys
import uuid
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from pathlib import Path

from .charts import build_charts
from .config import Config
from .data_sources import DataSourceError, ReportPeriod, convert_to_base, fetch_fx_rates, load_sales
from .emailer import build_alert_email, build_report_email, deliver
from .excel_report import build_excel
from .metrics import compute_metrics
from .pdf_report import build_pdf
from .summary import generate_summary

log = logging.getLogger("weekly_report")


@dataclass
class RunResult:
    ok: bool
    run_id: str
    period: str
    files: dict[str, str] = field(default_factory=dict)
    email: str = ""
    summary_source: str = ""
    error: str = ""

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def check_data_quality(lines, period: ReportPeriod, min_orders: int) -> None:
    """Refuse to report on data that is obviously incomplete."""
    cur = lines[(lines["order_date"] >= period.start) & (lines["order_date"] <= period.end)]
    prev = lines[(lines["order_date"] >= period.prev_start) & (lines["order_date"] <= period.prev_end)]
    n_cur, n_prev = cur["order_id"].nunique(), prev["order_id"].nunique()
    if n_cur < min_orders:
        raise DataSourceError("sales database", f"only {n_cur} orders found for the report week",
                              "the nightly sync may not have run")
    if n_prev == 0:
        raise DataSourceError("sales database", "no orders found for the comparison week",
                              "week-over-week changes can't be computed")
    last_day = cur["order_date"].max()
    if last_day < period.end:
        raise DataSourceError("sales database", "data is stale",
                              f"latest order is from {last_day}, report week ends {period.end}")
    days_with_orders = set(cur["order_date"].unique())
    missing = [d for d in (date.fromordinal(period.start.toordinal() + i) for i in range(7)) if d not in days_with_orders]
    if missing:
        raise DataSourceError("sales database", "days with zero orders in the report week",
                              ", ".join(str(d) for d in missing))


def run(cfg: Config, period: ReportPeriod, run_id: str | None = None) -> RunResult:
    run_id = run_id or f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
    out_dir = cfg.output_dir / f"week-ending-{period.end.isoformat()}"
    out_dir.mkdir(parents=True, exist_ok=True)
    result = RunResult(ok=False, run_id=run_id, period=period.label)
    log.info("Run %s: building report for %s", run_id, period.label)

    try:
        # 1. Data sources -- any problem here becomes an alert, never a half-built report.
        lines = load_sales(cfg.db_path, period)
        check_data_quality(lines, period, cfg.min_orders_per_week)
        log.info("Loaded %d order lines from %s", len(lines), cfg.db_path)
        fx = fetch_fx_rates(cfg.fx_api_url, cfg.report_currency, sorted(lines["currency"].unique()), period,
                            timeout=cfg.fx_timeout_s)
        log.info("Fetched exchange rates for %s", ", ".join(fx.columns) or "-")
        lines = convert_to_base(lines, fx, cfg.report_currency)
    except DataSourceError as exc:
        log.error("Data source failure: %s", exc)
        result.error = str(exc)
        alert = build_alert_email(cfg.store_name, period.label, exc.source, exc.reason, exc.detail, run_id,
                                  cfg.email_from, cfg.alert_to)
        try:
            result.email = "alert " + deliver(alert, enabled=cfg.email_enabled, region=cfg.aws_region,
                                              out_dir=out_dir, stem="alert_email")
        except Exception as send_exc:  # the alert itself failed: make sure the scheduler sees a failure
            log.exception("Could not send the alert email")
            result.email = f"alert FAILED: {send_exc}"
        result.files["alert_preview"] = str(out_dir / "alert_email_preview.html")
        return result

    # 2. Numbers, charts, narrative
    m = compute_metrics(lines, fx, period, cfg.store_name, cfg.report_currency)
    charts = build_charts(m, out_dir)
    summary = generate_summary(m, cfg.anthropic_model, enabled=cfg.ai_summary_enabled)
    result.summary_source = summary.source
    log.info("Summary (%s): %s", summary.source, summary.headline)

    # 3. Report files
    stem = f"weekly_report_{period.end.isoformat()}"
    attachments: list[Path] = []
    if cfg.make_pdf:
        attachments.append(build_pdf(m, summary, charts, out_dir / f"{stem}.pdf"))
    if cfg.make_excel:
        attachments.append(build_excel(m, summary, charts, lines, out_dir / f"{stem}.xlsx"))
    result.files.update({p.suffix.lstrip("."): str(p) for p in attachments})
    result.files["charts"] = str(out_dir)

    # 4. Email
    email = build_report_email(m, summary, cfg.email_from, cfg.email_to, charts["daily"], attachments)
    result.email = deliver(email, enabled=cfg.email_enabled, region=cfg.aws_region, out_dir=out_dir,
                           stem="report_email")
    result.files["email_preview"] = str(out_dir / "report_email_preview.html")
    result.ok = True
    log.info("Run %s finished: %s", run_id, result.email)
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build (and optionally email) the weekly business report.")
    ap.add_argument("--week-ending", type=date.fromisoformat, help="Sunday that ends the report week")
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
    period = ReportPeriod.ending(args.week_ending) if args.week_ending else ReportPeriod.last_full_week()
    if args.simulate_failure == "fx":
        cfg = replace(cfg, fx_api_url="http://127.0.0.1:9/unreachable", fx_timeout_s=3)
    elif args.simulate_failure == "db":
        cfg = replace(cfg, db_path=cfg.db_path.with_name("missing.db"))
    elif args.simulate_failure == "stale":
        period = ReportPeriod.ending(period.end + timedelta(days=7))

    result = run(cfg, period)
    print()
    for k, v in result.as_dict().items():
        if isinstance(v, dict):
            for fk, fv in v.items():
                print(f"  {'file:' + fk:16} {fv}")
        elif v:
            print(f"  {k:16} {v}")
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
