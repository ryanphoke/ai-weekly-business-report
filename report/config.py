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


def _list(name: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, "").split(",") if x.strip()]


@dataclass
class Config:
    store_name: str = field(default_factory=lambda: os.getenv("STORE_NAME", "Northwind Outdoor Co."))
    db_path: Path = field(default_factory=lambda: Path(os.getenv("SALES_DB_PATH", ROOT / "data" / "store.db")))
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

    # Output formats
    make_pdf: bool = field(default_factory=lambda: _bool("MAKE_PDF", True))
    make_excel: bool = field(default_factory=lambda: _bool("MAKE_EXCEL", True))

    # Data-quality guardrails: below these the run alerts instead of reporting.
    min_orders_per_week: int = field(default_factory=lambda: int(os.getenv("MIN_ORDERS_PER_WEEK", "1")))
