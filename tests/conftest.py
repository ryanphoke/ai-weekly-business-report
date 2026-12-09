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
