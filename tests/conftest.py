import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from generate_sample_data import generate  # noqa: E402
from report.data_sources import ReportPeriod  # noqa: E402

PERIOD = ReportPeriod.ending(date(2026, 11, 15))

# Settings that reach the outside world. The workflow sets them for the whole job (and a local .env
# may too), so without this a test run would ping the real cron monitor, post to the real Slack
# channel or call the Claude API. Tests that need one pass it explicitly to Config.
LIVE_SETTINGS = ["HEARTBEAT_URL", "SLACK_WEBHOOK_URL", "ANTHROPIC_API_KEY", "EMAIL_ENABLED",
                 "REPORT_FROM_EMAIL", "REPORT_TO_EMAILS", "ALERT_TO_EMAILS", "SALES_SHEET_ID",
                 "GOOGLE_SERVICE_ACCOUNT_FILE", "SALES_SOURCE", "REPORT_PERIOD"]


@pytest.fixture(autouse=True)
def no_live_settings(monkeypatch):
    for name in LIVE_SETTINGS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="session")
def sample_db(tmp_path_factory) -> Path:
    db = tmp_path_factory.mktemp("data") / "store.db"
    generate(db, end=date(2026, 11, 16), days=60, seed=7)
    return db


@pytest.fixture
def fixed_fx() -> pd.DataFrame:
    """Offline exchange rates so tests never touch the network."""
    days = pd.date_range(PERIOD.prev_start, PERIOD.end, freq="D").date
    fx = pd.DataFrame({"CAD": 1.40, "EUR": 0.90, "GBP": 0.80}, index=pd.Index(days, name="date"))
    return fx


@pytest.fixture
def period() -> ReportPeriod:
    return PERIOD
