from datetime import date

import pandas as pd
import pytest

from report.data_sources import ReportPeriod, convert_to_base, load_sales
from report.metrics import compute_metrics, metrics_to_facts, pct_change


def _lines(rows):
    df = pd.DataFrame(rows, columns=["order_id", "ordered_at", "currency", "status", "customer_id", "country",
                                     "customer_created_at", "sku", "product", "category", "quantity", "unit_price"])
    df["ordered_at"] = pd.to_datetime(df["ordered_at"])
    df["customer_created_at"] = pd.to_datetime(df["customer_created_at"])
    df["order_date"] = df["ordered_at"].dt.date
    return df


def test_last_full_week_is_previous_mon_to_sun():
    p = ReportPeriod.last_full_week(date(2026, 12, 7))  # a Monday
    assert (p.start, p.end) == (date(2026, 11, 30), date(2026, 12, 6))
    p = ReportPeriod.last_full_week(date(2026, 12, 9))  # a Wednesday
    assert (p.start, p.end) == (date(2026, 11, 30), date(2026, 12, 6))


def test_pct_change_handles_zero():
    assert pct_change(110, 100) == pytest.approx(10)
    assert pct_change(5, 0) is None


def test_currency_conversion_and_kpis():
    period = ReportPeriod.ending(date(2026, 11, 15))
    rows = [
        # this week: one USD order, one EUR order, one refunded order
        (1, "2026-11-10 10:00", "USD", "completed", 1, "US", "2026-11-10", "A", "Tent", "Camping", 2, 100.0),
        (2, "2026-11-11 10:00", "EUR", "completed", 2, "DE", "2026-01-01", "B", "Jacket", "Apparel", 1, 90.0),
        (3, "2026-11-12 10:00", "USD", "refunded", 3, "US", "2026-11-12", "A", "Tent", "Camping", 1, 100.0),
        # last week
        (4, "2026-11-04 10:00", "USD", "completed", 2, "DE", "2026-01-01", "A", "Tent", "Camping", 1, 100.0),
    ]
    lines = _lines(rows)
    days = pd.date_range(period.prev_start, period.end, freq="D").date
    fx = pd.DataFrame({"EUR": 0.9}, index=pd.Index(days, name="date"))
    lines = convert_to_base(lines, fx, "USD")
    assert lines.loc[lines.order_id == 2, "revenue"].item() == pytest.approx(100.0)  # 90 EUR / 0.9

    m = compute_metrics(lines, fx, period, "Test", "USD")
    k = m.kpis
    assert k["revenue"].current == pytest.approx(300.0)       # refunded order excluded
    assert k["revenue"].previous == pytest.approx(100.0)
    assert k["revenue"].change_pct == pytest.approx(200.0)
    assert k["orders"].current == 2
    assert k["aov"].current == pytest.approx(150.0)
    assert k["new_customers"].current == 1                    # customer 1 created this week
    assert k["refund_rate"].current == pytest.approx(33.33, abs=0.01)
    assert m.top_products.iloc[0]["product"] == "Tent"
    assert set(m.categories["category"]) == {"Camping", "Apparel"}


def test_metrics_on_generated_data_are_consistent(sample_db, fixed_fx, period):
    lines = convert_to_base(load_sales(sample_db, period), fixed_fx, "USD")
    m = compute_metrics(lines, fixed_fx, period, "Test", "USD")
    total = m.kpis["revenue"].current
    assert total > 0
    assert m.categories["revenue"].sum() == pytest.approx(total, abs=0.05)
    assert m.markets["revenue"].sum() == pytest.approx(total, abs=0.05)
    assert m.daily["revenue"].sum() == pytest.approx(total, abs=0.05)
    assert len(m.daily) == 7
    facts = metrics_to_facts(m)
    assert facts["kpis"]["revenue"]["this_week"].startswith("$")
    assert len(facts["top_products"]) == 5
