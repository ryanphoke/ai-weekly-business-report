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
    """The week being reported (Mon-Sun) and the week before it."""

    start: date  # Monday
    end: date    # Sunday (inclusive)

    @property
    def prev_start(self) -> date:
        return self.start - timedelta(days=7)

    @property
    def prev_end(self) -> date:
        return self.end - timedelta(days=7)

    @property
    def label(self) -> str:
        if self.start.year == self.end.year:
            return f"{self.start:%b %d} - {self.end:%b %d, %Y}"
        return f"{self.start:%b %d, %Y} - {self.end:%b %d, %Y}"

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
    """Order lines for the report week *and* the prior week (for week-over-week deltas)."""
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
