"""AWS Lambda entry point, invoked by EventBridge Scheduler (Mondays, and the 1st if monthly is on).

Event (all optional):
    {"period": "month"}             # "week" (default) or "month": the last full one
    {"week_ending": "2026-11-29"}   # re-run a specific week
    {"month": "2026-11"}            # re-run a specific month
"""
from __future__ import annotations

import logging
import os
from datetime import date
from pathlib import Path

logging.getLogger().setLevel(logging.INFO)
log = logging.getLogger("weekly_report.lambda")

# Lambda's filesystem is read-only except /tmp.
os.environ.setdefault("OUTPUT_DIR", "/tmp/output")
os.environ.setdefault("MPLCONFIGDIR", "/tmp/matplotlib")


def _load_secrets() -> None:
    """Pull the Claude API key from SSM Parameter Store (SecureString) instead of a plain env var."""
    param = os.getenv("ANTHROPIC_API_KEY_SSM_PARAM")
    if param and not os.getenv("ANTHROPIC_API_KEY"):
        import boto3

        value = boto3.client("ssm").get_parameter(Name=param, WithDecryption=True)["Parameter"]["Value"]
        os.environ["ANTHROPIC_API_KEY"] = value


def _demo_database() -> None:
    """Demo mode: build a fresh fake store database so 'last week' always has data."""
    if os.getenv("REGENERATE_SAMPLE_DATA", "false").lower() == "true":
        from datetime import timedelta

        from scripts.generate_sample_data import generate

        db = Path("/tmp/store.db")
        generate(db, end=date.today() - timedelta(days=1))
        os.environ["SALES_DB_PATH"] = str(db)


def handler(event, context):
    _load_secrets()
    _demo_database()

    from report.config import Config
    from report.data_sources import ReportPeriod
    from report.main import run

    event = event or {}
    if event.get("week_ending"):
        period = ReportPeriod.ending(date.fromisoformat(event["week_ending"]))
    elif event.get("month"):
        period = ReportPeriod.parse_month(event["month"])
    else:
        period = ReportPeriod.latest(event.get("period") or os.getenv("REPORT_PERIOD", "week"))
    run_id = getattr(context, "aws_request_id", None)
    result = run(Config(), period, run_id=run_id)
    log.info("Result: %s", result.as_dict())

    # A data-source failure has already produced an alert email, so the invocation "succeeds" and the
    # scheduler doesn't retry (which would send duplicate alerts). If even the alert couldn't be sent,
    # fail loudly so the CloudWatch alarm on Lambda errors fires.
    if not result.ok and "FAILED" in result.email:
        raise RuntimeError(f"Report failed and alert could not be sent: {result.error} / {result.email}")
    return result.as_dict()
