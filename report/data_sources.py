"""Data sources: the store's sales database and a public exchange-rate API.

Every failure here raises ``DataSourceError`` with a human-readable reason. The
pipeline catches it and sends an alert email instead of a broken report.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests


class DataSourceError(RuntimeError):
    """A data source is unavailable or returned data we can't trust."""

    def __init__(self, source: str, reason: str, detail: str = ""):
        self.source, self.reason, self.detail = source, reason, detail
        super().__init__(f"[{source}] {reason}" + (f" ({detail})" if detail else ""))


@dataclass(frozen=True)
class ReportPeriod:
    """The period being reported and the one before it, for comparisons.

    ``kind="week"``: Monday-Sunday, compared with the previous Monday-Sunday.
    ``kind="month"``: a calendar month, compared with the previous calendar month.
    Every label the report prints (headings, column names, file names) comes from here,
    so the PDF, spreadsheet, email and AI summary always agree on what is being compared.
    """

    start: date
    end: date    # inclusive
    kind: str = "week"

    def __post_init__(self):
        if self.kind not in ("week", "month"):
            raise ValueError(f"unknown period kind {self.kind!r}")

    # -- comparison period ---------------------------------------------------
    @property
    def prev_start(self) -> date:
        if self.kind == "month":
            return (self.start - timedelta(days=1)).replace(day=1)
        return self.start - timedelta(days=7)

    @property
    def prev_end(self) -> date:
        if self.kind == "month":
            return self.start - timedelta(days=1)
        return self.end - timedelta(days=7)

    @property
    def days(self) -> list[date]:
        return [self.start + timedelta(days=i) for i in range((self.end - self.start).days + 1)]

    # -- wording -------------------------------------------------------------
    @property
    def noun(self) -> str:
        return self.kind  # "week" / "month"

    @property
    def cadence(self) -> str:
        return "Monthly" if self.kind == "month" else "Weekly"

    @property
    def label(self) -> str:
        if self.kind == "month":
            return f"{self.start:%B %Y}"
        if self.start.year == self.end.year:
            return f"{self.start:%b %d} - {self.end:%b %d, %Y}"
        return f"{self.start:%b %d, %Y} - {self.end:%b %d, %Y}"

    @property
    def prev_label(self) -> str:
        if self.kind == "month":
            return f"{self.prev_start:%B %Y}"
        return f"{self.prev_start:%b %d} - {self.prev_end:%b %d, %Y}"

    @property
    def heading(self) -> str:
        return self.label if self.kind == "month" else f"Week of {self.label}"

    @property
    def this_col(self) -> str:
        return f"This {self.noun}"

    @property
    def last_col(self) -> str:
        return f"Last {self.noun}"

    @property
    def vs_last(self) -> str:
        return f"vs. last {self.noun}"

    @property
    def vs_last_short(self) -> str:
        return "vs last mo" if self.kind == "month" else "vs last wk"

    @property
    def method_note(self) -> str:
        if self.kind == "month":
            return "Month-over-month changes compare the calendar month with the previous calendar month."
        return "Week-over-week changes compare Monday-Sunday with the previous Monday-Sunday."

    @property
    def schedule_note(self) -> str:
        return ("Sent automatically on the 1st of each month." if self.kind == "month"
                else "Sent automatically every Monday morning.")

    # -- file names ----------------------------------------------------------
    @property
    def slug(self) -> str:
        """Folder / marker name: ``week-ending-2026-11-15`` or ``month-2026-11``."""
        return f"month-{self.start:%Y-%m}" if self.kind == "month" else f"week-ending-{self.end.isoformat()}"

    @property
    def file_stem(self) -> str:
        return f"monthly_report_{self.start:%Y-%m}" if self.kind == "month" else f"weekly_report_{self.end.isoformat()}"

    # -- constructors --------------------------------------------------------
    @classmethod
    def last_full_week(cls, today: date | None = None) -> "ReportPeriod":
        """The most recent Monday-Sunday week that has fully ended before ``today``."""
        today = today or date.today()
        last_sunday = today - timedelta(days=today.weekday() + 1)
        return cls(start=last_sunday - timedelta(days=6), end=last_sunday)

    @classmethod
    def ending(cls, sunday: date) -> "ReportPeriod":
        if sunday.weekday() != 6:
            raise ValueError(f"{sunday} is not a Sunday")
        return cls(start=sunday - timedelta(days=6), end=sunday)

    @classmethod
    def month(cls, year: int, month: int) -> "ReportPeriod":
        start = date(year, month, 1)
        nxt = date(year + (month == 12), month % 12 + 1, 1)
        return cls(start=start, end=nxt - timedelta(days=1), kind="month")

    @classmethod
    def parse_month(cls, text: str) -> "ReportPeriod":
        """``"2026-11"`` -> November 2026."""
        try:
            y, m = (int(x) for x in text.split("-"))
            return cls.month(y, m)
        except ValueError as exc:
            raise ValueError(f"{text!r} is not a month like 2026-11") from exc

    @classmethod
    def last_full_month(cls, today: date | None = None) -> "ReportPeriod":
        today = today or date.today()
        last_day = today.replace(day=1) - timedelta(days=1)
        return cls.month(last_day.year, last_day.month)

    @classmethod
    def latest(cls, kind: str, today: date | None = None) -> "ReportPeriod":
        return cls.last_full_month(today) if kind == "month" else cls.last_full_week(today)


# ---------------------------------------------------------------------------
# Sales database
# ---------------------------------------------------------------------------
SALES_QUERY = """
SELECT o.order_id,
       o.ordered_at,
       o.currency,
       o.status,
       o.customer_id,
       c.country,
       c.created_at  AS customer_created_at,
       i.sku,
       p.name        AS product,
       p.category,
       i.quantity,
       i.unit_price
FROM orders o
JOIN customers c   ON c.customer_id = o.customer_id
JOIN order_items i ON i.order_id = o.order_id
JOIN products p    ON p.sku = i.sku
WHERE o.ordered_at >= :start AND o.ordered_at < :end_exclusive
"""


def load_sales(db_path: Path, period: ReportPeriod) -> pd.DataFrame:
    """Order lines for the report period *and* the one before it (for the comparison)."""
    if not Path(db_path).exists():
        raise DataSourceError("sales database", "database file not found", str(db_path))
    try:
        # Open read-only: a reporting job should never be able to modify the source of truth.
        con = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
        try:
            df = pd.read_sql_query(
                SALES_QUERY,
                con,
                params={"start": period.prev_start.isoformat(),
                        "end_exclusive": (period.end + timedelta(days=1)).isoformat()},
                parse_dates=["ordered_at", "customer_created_at"],
            )
        finally:
            con.close()
    except (sqlite3.Error, pd.errors.DatabaseError) as exc:
        raise DataSourceError("sales database", "query failed", str(exc)) from exc

    required = {"order_id", "ordered_at", "currency", "status", "sku", "quantity", "unit_price"}
    missing = required - set(df.columns)
    if missing:
        raise DataSourceError("sales database", "schema changed: missing columns", ", ".join(sorted(missing)))
    if df[["unit_price", "quantity"]].isna().any().any():
        raise DataSourceError("sales database", "null prices or quantities in order lines")
    df["order_date"] = df["ordered_at"].dt.date
    return df


# ---------------------------------------------------------------------------
# Spreadsheet sources: a CSV export or a Google Sheet
# ---------------------------------------------------------------------------
# One row per order line. Required columns are the minimum to compute the report; the
# optional ones get sensible defaults so a plain export from a store or POS still works.
SHEET_REQUIRED = ["order_id", "ordered_at", "currency", "status", "customer_id", "sku", "quantity", "unit_price"]
SHEET_OPTIONAL = {"country": "Unknown", "product": None, "category": "Uncategorized", "customer_created_at": None}
VALID_STATUSES = {"completed", "refunded", "cancelled", "pending"}


def order_lines_from_table(df: pd.DataFrame, period: ReportPeriod, source: str) -> pd.DataFrame:
    """Validate a flat order-lines table and return the rows for the period and the one before it.

    Every problem (missing column, unparseable date or number, unknown status) becomes a
    ``DataSourceError`` naming the source and the first bad rows, so the alert email tells
    whoever maintains the sheet exactly what to fix.
    """
    df = df.copy()
    df.columns = [str(c).strip().lower().replace(" ", "_") for c in df.columns]
    df = df.dropna(how="all")
    df = df[~(df.astype(str).apply(lambda col: col.str.strip()).eq("")).all(axis=1)]  # blank sheet rows
    missing = [c for c in SHEET_REQUIRED if c not in df.columns]
    if missing:
        raise DataSourceError(source, "missing required columns", ", ".join(missing))
    if df.empty:
        raise DataSourceError(source, "no order rows found")

    def bad_rows(mask: pd.Series) -> str:
        rows = [str(i + 2) for i in df.index[mask][:5]]  # +2: header row, 1-based rows
        return "rows " + ", ".join(rows) + (" ..." if mask.sum() > 5 else "")

    df["ordered_at"] = pd.to_datetime(df["ordered_at"].astype(str).str.strip(), errors="coerce", format="mixed")
    if df["ordered_at"].isna().any():
        raise DataSourceError(source, "unreadable order dates", bad_rows(df["ordered_at"].isna()))
    for col in ("quantity", "unit_price"):
        cleaned = df[col].astype(str).str.replace(r"[,$€£\s]", "", regex=True)
        df[col] = pd.to_numeric(cleaned, errors="coerce")
        if df[col].isna().any():
            raise DataSourceError(source, f"non-numeric {col}", bad_rows(df[col].isna()))
    df["status"] = df["status"].astype(str).str.strip().str.lower()
    unknown = ~df["status"].isin(VALID_STATUSES)
    if unknown.any():
        raise DataSourceError(source, "unknown order status", f"{bad_rows(unknown)}: "
                              + ", ".join(sorted(df.loc[unknown, "status"].unique())[:5]))
    df["currency"] = df["currency"].astype(str).str.strip().str.upper()
    for col in ("order_id", "customer_id", "sku"):
        df[col] = df[col].astype(str).str.strip()

    for col, default in SHEET_OPTIONAL.items():
        if col not in df.columns:
            df[col] = default
    df["product"] = df["product"].fillna(df["sku"])
    if df["customer_created_at"].isna().all():
        # No signup date in the export: treat a customer's first order in the data as their start.
        df["customer_created_at"] = df.groupby("customer_id")["ordered_at"].transform("min")
    df["customer_created_at"] = pd.to_datetime(df["customer_created_at"], errors="coerce", format="mixed")
    df["customer_created_at"] = df["customer_created_at"].fillna(df["ordered_at"])

    df["order_date"] = df["ordered_at"].dt.date
    window = (df["order_date"] >= period.prev_start) & (df["order_date"] <= period.end)
    cols = ["order_id", "ordered_at", "currency", "status", "customer_id", "country", "customer_created_at",
            "sku", "product", "category", "quantity", "unit_price", "order_date"]
    return df.loc[window, cols].reset_index(drop=True)


def load_sales_csv(path: Path, period: ReportPeriod) -> pd.DataFrame:
    """Order lines from a CSV export (e.g. a nightly export from the store or POS)."""
    source = "sales CSV"
    if not Path(path).exists():
        raise DataSourceError(source, "file not found", str(path))
    try:
        df = pd.read_csv(path, dtype=str, keep_default_na=False, na_values=[""])
    except (pd.errors.ParserError, UnicodeDecodeError, pd.errors.EmptyDataError) as exc:
        raise DataSourceError(source, "could not read the file", str(exc)) from exc
    return order_lines_from_table(df, period, source)


def load_sales_sheet(sheet_id: str, tab: str, period: ReportPeriod, credentials_file: str | None = None,
                     fetch_records=None) -> pd.DataFrame:
    """Order lines from a Google Sheet tab, read with a service account (share the sheet with it, Viewer)."""
    source = "Google Sheet"
    if not sheet_id:
        raise DataSourceError(source, "SALES_SHEET_ID is not set")
    try:
        if fetch_records is None:
            import gspread  # imported lazily: only needed when the sheet is the source

            # Read-only scope: the report can never change the sheet it reads from.
            kwargs = {"scopes": ["https://www.googleapis.com/auth/spreadsheets.readonly"]}
            if credentials_file:
                kwargs["filename"] = credentials_file
            gc = gspread.service_account(**kwargs)
            records = gc.open_by_key(sheet_id).worksheet(tab).get_all_records(numericise_ignore=["all"])
        else:
            records = fetch_records(sheet_id, tab)
    except DataSourceError:
        raise
    except Exception as exc:  # gspread / google-auth raise many types; all mean "couldn't read the sheet"
        name = type(exc).__name__
        reason = {"SpreadsheetNotFound": "sheet not found or not shared with the service account",
                  "WorksheetNotFound": f"tab {tab!r} not found"}.get(name, "could not read the sheet")
        raise DataSourceError(source, reason, f"{name}: {exc}"[:300]) from exc
    return order_lines_from_table(pd.DataFrame(records), period, source)


# ---------------------------------------------------------------------------
# Exchange rates (public API)
# ---------------------------------------------------------------------------
def fetch_fx_rates(api_url: str, base: str, currencies: list[str], period: ReportPeriod,
                   timeout: float = 15.0, session: requests.Session | None = None) -> pd.DataFrame:
    """Daily rates as ``units of <currency> per 1 <base>``, one row per calendar day.

    The ECB publishes rates on business days only, so the request starts a few days
    early and weekend/holiday gaps are forward-filled from the last published rate.
    """
    currencies = sorted({c for c in currencies if c != base})
    days = pd.date_range(period.prev_start, period.end, freq="D").date
    if not currencies:
        return pd.DataFrame(index=pd.Index(days, name="date"))

    start = period.prev_start - timedelta(days=5)
    url = f"{api_url.rstrip('/')}/{start.isoformat()}..{period.end.isoformat()}"
    http = session or requests
    try:
        resp = http.get(url, params={"base": base, "symbols": ",".join(currencies)}, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
    except requests.Timeout as exc:
        raise DataSourceError("exchange-rate API", f"timed out after {timeout:.0f}s", url) from exc
    except requests.HTTPError as exc:
        raise DataSourceError("exchange-rate API", f"HTTP {exc.response.status_code}", url) from exc
    except requests.ConnectionError as exc:
        raise DataSourceError("exchange-rate API", "could not connect", url) from exc
    except (requests.RequestException, ValueError) as exc:
        raise DataSourceError("exchange-rate API", "request failed", str(exc)) from exc

    rates = payload.get("rates") or {}
    if not rates:
        raise DataSourceError("exchange-rate API", "response contained no rates", url)

    fx = pd.DataFrame.from_dict(rates, orient="index")
    fx.index = pd.to_datetime(fx.index).date
    missing = set(currencies) - set(fx.columns)
    if missing:
        raise DataSourceError("exchange-rate API", "currencies missing from response", ", ".join(sorted(missing)))

    fx = fx.sort_index().reindex(sorted(set(fx.index) | set(days))).ffill().loc[list(days), currencies]
    if fx.isna().any().any():
        raise DataSourceError("exchange-rate API", "no rate available for some days in the report window")
    if (fx <= 0).any().any():
        raise DataSourceError("exchange-rate API", "non-positive exchange rate returned")
    fx.index.name = "date"
    return fx


def convert_to_base(sales: pd.DataFrame, fx: pd.DataFrame, base: str) -> pd.DataFrame:
    """Add ``revenue`` (line total in the base currency) to each order line."""
    df = sales.copy()
    local_total = df["quantity"] * df["unit_price"]
    rate = pd.Series(1.0, index=df.index)
    foreign = df["currency"] != base
    if foreign.any():
        long = fx.stack().rename("rate").reset_index()
        long.columns = ["order_date", "currency", "rate"]
        merged = df.loc[foreign, ["order_date", "currency"]].merge(long, how="left", on=["order_date", "currency"])
        if merged["rate"].isna().any():
            bad = merged.loc[merged["rate"].isna(), "currency"].unique()
            raise DataSourceError("exchange-rate API", "no rate for currency used in orders", ", ".join(bad))
        rate.loc[foreign] = merged["rate"].to_numpy()
    df["revenue"] = (local_total / rate).round(2)
    return df
