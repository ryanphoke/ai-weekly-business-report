"""Runtime configuration, read from environment variables (and a local .env file if present)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

try:  # .env is a local-development convenience; Lambda / GitHub Actions set real env vars.
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except ImportError:  # pragma: no cover
    pass


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _float_or_none(name: str, default: str = "") -> float | None:
    """A number, or None when the variable is blank / 'off' (used to switch a threshold off)."""
    raw = os.getenv(name, default).strip().lower()
    return None if raw in {"", "off", "none", "false"} else float(raw)


def _list(name: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, "").split(",") if x.strip()]


@dataclass
class Config:
    store_name: str = field(default_factory=lambda: os.getenv("STORE_NAME", "Northwind Outdoor Co."))
    db_path: Path = field(default_factory=lambda: Path(os.getenv("SALES_DB_PATH", ROOT / "data" / "store.db")))
    # Where the order data comes from: "sqlite" (default), "csv" or "sheets"
    sales_source: str = field(default_factory=lambda: os.getenv("SALES_SOURCE", "sqlite").strip().lower())
    csv_path: Path = field(default_factory=lambda: Path(os.getenv("SALES_CSV_PATH", ROOT / "data" / "orders.csv")))
    sheet_id: str = field(default_factory=lambda: os.getenv("SALES_SHEET_ID", ""))
    sheet_tab: str = field(default_factory=lambda: os.getenv("SALES_SHEET_TAB", "Orders"))
    google_credentials_file: str = field(default_factory=lambda: os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", ""))

    # "week" (Mon-Sun, the default) or "month" (calendar month)
    period_kind: str = field(default_factory=lambda: os.getenv("REPORT_PERIOD", "week").strip().lower())
    output_dir: Path = field(default_factory=lambda: Path(os.getenv("OUTPUT_DIR", ROOT / "output")))
    report_currency: str = field(default_factory=lambda: os.getenv("REPORT_CURRENCY", "USD"))

    # Public exchange-rate API (Frankfurter, ECB reference rates, no key needed)
    fx_api_url: str = field(default_factory=lambda: os.getenv("FX_API_URL", "https://api.frankfurter.dev/v1"))
    fx_timeout_s: float = field(default_factory=lambda: float(os.getenv("FX_TIMEOUT_SECONDS", "15")))

    # Claude
    anthropic_model: str = field(default_factory=lambda: os.getenv("ANTHROPIC_MODEL", "claude-opus-5-5"))
    ai_summary_enabled: bool = field(default_factory=lambda: _bool("AI_SUMMARY_ENABLED", True))

    # Email (Amazon SES)
    email_enabled: bool = field(default_factory=lambda: _bool("EMAIL_ENABLED", False))
    aws_region: str = field(default_factory=lambda: os.getenv("AWS_REGION", "us-east-1"))
    email_from: str = field(default_factory=lambda: os.getenv("REPORT_FROM_EMAIL", ""))
    email_to: list[str] = field(default_factory=lambda: _list("REPORT_TO_EMAILS"))
    alert_to: list[str] = field(default_factory=lambda: _list("ALERT_TO_EMAILS") or _list("REPORT_TO_EMAILS"))

    # Slack (incoming webhook). Blank = off.
    slack_webhook_url: str = field(default_factory=lambda: os.getenv("SLACK_WEBHOOK_URL", ""))

    # Dead-man's switch: pinged on success, <url>/fail on failure (healthchecks.io-style URLs,
    # e.g. the script health monitor). If the job never runs at all, the monitor notices the silence.
    heartbeat_url: str = field(default_factory=lambda: os.getenv("HEARTBEAT_URL", ""))

    # Business thresholds: the report still goes out, with a "heads up" callout at the top and a
    # Slack message. Blank or "off" turns a rule off.
    alert_revenue_drop_pct: float | None = field(default_factory=lambda: _float_or_none("ALERT_REVENUE_DROP_PCT", "20"))
    alert_orders_drop_pct: float | None = field(default_factory=lambda: _float_or_none("ALERT_ORDERS_DROP_PCT", "25"))
    alert_refund_rate_max: float | None = field(default_factory=lambda: _float_or_none("ALERT_REFUND_RATE_MAX", "8"))

    # Output formats
    make_pdf: bool = field(default_factory=lambda: _bool("MAKE_PDF", True))
    make_excel: bool = field(default_factory=lambda: _bool("MAKE_EXCEL", True))

    # Data-quality guardrails: below these the run alerts instead of reporting.
    min_orders_per_week: int = field(default_factory=lambda: int(os.getenv("MIN_ORDERS_PER_WEEK", "1")))

    def __post_init__(self):
        if self.sales_source not in {"sqlite", "csv", "sheets"}:
            raise ValueError(f"SALES_SOURCE must be sqlite, csv or sheets, not {self.sales_source!r}")
        if self.period_kind not in {"week", "month"}:
            raise ValueError(f"REPORT_PERIOD must be week or month, not {self.period_kind!r}")
