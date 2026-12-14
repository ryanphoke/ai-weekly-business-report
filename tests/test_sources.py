"""CSV and Google Sheets as the data source: same numbers as the database, clear errors when a sheet is wrong."""
import sqlite3
from dataclasses import replace

import pandas as pd
import pytest

from report import main as pipeline
from report.config import Config
from report.data_sources import (SALES_QUERY, DataSourceError, convert_to_base, load_sales, load_sales_csv,
                                 load_sales_sheet, order_lines_from_table)
from report.metrics import compute_metrics


def _export_all(db) -> pd.DataFrame:
    """Every order line in the database, as a store export would have it."""
    con = sqlite3.connect(db)
    try:
        return pd.read_sql_query(SALES_QUERY, con, params={"start": "2000-01-01", "end_exclusive": "2100-01-01"})
    finally:
        con.close()


@pytest.fixture(scope="session")
def orders_csv(sample_db, tmp_path_factory):
    path = tmp_path_factory.mktemp("csv") / "orders.csv"
    _export_all(sample_db).to_csv(path, index=False)
    return path


def _kpis(lines, fx, period):
    m = compute_metrics(convert_to_base(lines, fx, "USD"), fx, period, "T", "USD")
    return {k: (v.current, v.previous) for k, v in m.kpis.items()}


def test_csv_gives_the_same_numbers_as_the_database(sample_db, orders_csv, fixed_fx, period):
    from_db = load_sales(sample_db, period)
    from_csv = load_sales_csv(orders_csv, period)
    assert len(from_csv) == len(from_db)
    assert _kpis(from_csv, fixed_fx, period) == _kpis(from_db, fixed_fx, period)


def test_sheet_gives_the_same_numbers_as_the_database(sample_db, fixed_fx, period):
    # gspread returns a list of dicts with every cell as a string; the fake does the same
    records = _export_all(sample_db).astype(str).to_dict("records")
    calls = []

    def fetch(sheet_id, tab):
        calls.append((sheet_id, tab))
        return records

    from_sheet = load_sales_sheet("sheet123", "Orders", period, fetch_records=fetch)
    assert calls == [("sheet123", "Orders")]
    assert _kpis(from_sheet, fixed_fx, period) == _kpis(load_sales(sample_db, period), fixed_fx, period)


def _table(rows, **overrides):
    base = {"order_id": "1", "ordered_at": "2026-11-10 10:00", "currency": "usd", "status": "Completed",
            "customer_id": "c1", "sku": "A", "quantity": "2", "unit_price": "$1,200.50"}
    return pd.DataFrame([{**base, **r} for r in rows]).assign(**overrides)


def test_messy_but_valid_sheet_is_cleaned(period):
    df = _table([{}, {"order_id": "2", "ordered_at": "11/11/2026", "customer_id": "c2"},
                 {k: "" for k in ("order_id", "ordered_at", "currency", "status", "customer_id", "sku",
                                  "quantity", "unit_price")}])  # a blank row at the bottom
    df.columns = [c.upper().replace("_", " ") for c in df.columns]  # "Order Id", "Unit Price" style headers
    out = order_lines_from_table(df, period, "sales CSV")
    assert len(out) == 2
    assert out["unit_price"].tolist() == [1200.5, 1200.5]
    assert set(out["status"]) == {"completed"} and set(out["currency"]) == {"USD"}
    # optional columns filled in
    assert set(out["category"]) == {"Uncategorized"} and out["product"].tolist() == ["A", "A"]
    assert set(out["country"]) == {"Unknown"}


def test_rows_outside_the_window_are_dropped(period):
    df = _table([{}, {"order_id": "9", "ordered_at": "2026-10-01"}, {"order_id": "8", "ordered_at": "2026-11-16"}])
    assert order_lines_from_table(df, period, "x")["order_id"].tolist() == ["1"]


@pytest.mark.parametrize("bad,reason,detail", [
    ({"ordered_at": "next tuesday"}, "unreadable order dates", "rows 3"),
    ({"quantity": "two"}, "non-numeric quantity", "rows 3"),
    ({"unit_price": "n/a"}, "non-numeric unit_price", "rows 3"),
    ({"status": "shipped-ish"}, "unknown order status", "shipped-ish"),
])
def test_bad_cells_name_the_row(period, bad, reason, detail):
    df = _table([{}, bad])
    with pytest.raises(DataSourceError, match=reason) as e:
        order_lines_from_table(df, period, "Google Sheet")
    assert detail in e.value.detail
    assert e.value.source == "Google Sheet"


def test_missing_required_column(period):
    df = _table([{}]).drop(columns=["unit_price", "sku"])
    with pytest.raises(DataSourceError, match="missing required columns") as e:
        order_lines_from_table(df, period, "sales CSV")
    assert e.value.detail == "sku, unit_price"


def test_missing_csv_file(period, tmp_path):
    with pytest.raises(DataSourceError, match="file not found"):
        load_sales_csv(tmp_path / "nope.csv", period)


@pytest.mark.parametrize("exc_name,reason", [
    ("SpreadsheetNotFound", "not shared with the service account"),
    ("WorksheetNotFound", "tab 'Orders' not found"),
    ("TransportError", "could not read the sheet"),
])
def test_sheet_access_errors_become_alerts(period, exc_name, reason):
    exc_type = type(exc_name, (Exception,), {})

    def fetch(sheet_id, tab):
        raise exc_type("boom")

    with pytest.raises(DataSourceError, match=reason):
        load_sales_sheet("sheet123", "Orders", period, fetch_records=fetch)


def test_sheet_id_required(period):
    with pytest.raises(DataSourceError, match="SALES_SHEET_ID"):
        load_sales_sheet("", "Orders", period, fetch_records=lambda *a: [])


def test_pipeline_reads_csv_and_alerts_with_its_name(orders_csv, sample_db, tmp_path, period, monkeypatch, fixed_fx):
    monkeypatch.setattr(pipeline, "fetch_fx_rates", lambda *a, **k: fixed_fx)
    cfg = replace(Config(), sales_source="csv", csv_path=orders_csv, db_path=tmp_path / "unused.db",
                  output_dir=tmp_path / "out", email_enabled=False, ai_summary_enabled=False)
    assert pipeline.run(cfg, period).ok

    broken = tmp_path / "broken.csv"
    broken.write_text("order_id,ordered_at\n1,2026-11-10\n")
    r = pipeline.run(replace(cfg, csv_path=broken), period)
    assert not r.ok and "[sales CSV] missing required columns" in r.error


def test_config_rejects_unknown_source(monkeypatch):
    monkeypatch.setenv("SALES_SOURCE", "excel")
    with pytest.raises(ValueError, match="SALES_SOURCE"):
        Config()
