"""Turn raw order lines into the numbers a weekly (or monthly) business review needs.

Definitions (kept explicit so the AI summary, the PDF and the spreadsheet all agree):
  * Revenue      = sum of line totals of *completed* orders, converted to the report currency.
                   Refunded orders are excluded from revenue.
  * Orders       = count of completed orders.
  * AOV          = revenue / orders.
  * Units        = items sold on completed orders.
  * Customers    = distinct customers with a completed order.
  * New customers= customers whose first-ever order (account creation) was in the period.
  * Refund rate  = refunded orders / all orders placed in the period.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from .data_sources import ReportPeriod


def pct_change(cur: float, prev: float) -> float | None:
    if prev == 0:
        return None
    return (cur - prev) / prev * 100


@dataclass
class Kpi:
    key: str
    label: str
    current: float
    previous: float
    fmt: str  # "money", "int", "pct", "money2"
    higher_is_better: bool = True

    @property
    def change_pct(self) -> float | None:
        if self.fmt == "pct":  # for rates, report the change in percentage points instead
            return None
        return pct_change(self.current, self.previous)

    @property
    def change_pts(self) -> float | None:
        return self.current - self.previous if self.fmt == "pct" else None


@dataclass
class WeeklyMetrics:
    store_name: str
    currency: str
    period: ReportPeriod
    kpis: dict[str, Kpi]
    daily: pd.DataFrame            # date, weekday, revenue, prev_revenue, orders, prev_orders
    top_products: pd.DataFrame     # product, category, units, revenue, prev_revenue, change_pct
    categories: pd.DataFrame       # category, revenue, prev_revenue, change, change_pct, share
    markets: pd.DataFrame          # country, currency, orders, revenue, prev_revenue, change_pct, share
    fx_rates: dict[str, float]     # average rate during the report period (units per 1 base)
    notes: list[str] = field(default_factory=list)


def _week_slice(df: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    return df[(df["order_date"] >= start) & (df["order_date"] <= end)]


def _kpis(cur: pd.DataFrame, prev: pd.DataFrame, period: ReportPeriod) -> dict[str, Kpi]:
    def summarize(df: pd.DataFrame, start: date, end: date) -> dict[str, float]:
        done = df[df["status"] == "completed"]
        all_orders = df["order_id"].nunique()
        refunded = df.loc[df["status"] == "refunded", "order_id"].nunique()
        revenue = float(done["revenue"].sum())
        orders = int(done["order_id"].nunique())
        created = done.drop_duplicates("customer_id")["customer_created_at"].dt.date
        return {
            "revenue": round(revenue, 2),
            "orders": orders,
            "aov": round(revenue / orders, 2) if orders else 0.0,
            "units": int(done["quantity"].sum()),
            "customers": int(done["customer_id"].nunique()),
            "new_customers": int(((created >= start) & (created <= end)).sum()),
            "refund_rate": round(refunded / all_orders * 100, 2) if all_orders else 0.0,
        }

    c = summarize(cur, period.start, period.end)
    p = summarize(prev, period.prev_start, period.prev_end)
    spec = [
        ("revenue", "Revenue", "money", True),
        ("orders", "Orders", "int", True),
        ("aov", "Avg. order value", "money2", True),
        ("units", "Units sold", "int", True),
        ("customers", "Customers", "int", True),
        ("new_customers", "New customers", "int", True),
        ("refund_rate", "Refund rate", "pct", False),
    ]
    return {k: Kpi(k, label, c[k], p[k], fmt, better) for k, label, fmt, better in spec}


def compute_metrics(lines: pd.DataFrame, fx: pd.DataFrame, period: ReportPeriod,
                    store_name: str, currency: str, top_n: int = 5) -> WeeklyMetrics:
    cur = _week_slice(lines, period.start, period.end)
    prev = _week_slice(lines, period.prev_start, period.prev_end)
    kpis = _kpis(cur, prev, period)

    done_cur = cur[cur["status"] == "completed"]
    done_prev = prev[prev["status"] == "completed"]

    # Daily revenue, aligned day-for-day (Mon..Sun, or 1st..31st) so the two periods sit side by side.
    # When last month was shorter, its missing days count as zero (done_prev holds no rows past prev_end).
    def by_day(df: pd.DataFrame, start: date) -> pd.DataFrame:
        days = pd.date_range(start, periods=len(period.days), freq="D").date
        g = df.groupby("order_date").agg(revenue=("revenue", "sum"), orders=("order_id", "nunique"))
        return g.reindex(days, fill_value=0)

    d_cur, d_prev = by_day(done_cur, period.start), by_day(done_prev, period.prev_start)
    daily = pd.DataFrame({
        "date": d_cur.index,
        "weekday": [pd.Timestamp(d).strftime("%a") for d in d_cur.index],
        "revenue": d_cur["revenue"].round(2).to_numpy(),
        "prev_revenue": d_prev["revenue"].round(2).to_numpy(),
        "orders": d_cur["orders"].to_numpy(),
        "prev_orders": d_prev["orders"].to_numpy(),
    })

    # Products
    pc = done_cur.groupby(["product", "category"]).agg(units=("quantity", "sum"), revenue=("revenue", "sum"))
    pp = done_prev.groupby(["product", "category"]).agg(prev_revenue=("revenue", "sum"))
    products = pc.join(pp, how="left").fillna({"prev_revenue": 0}).reset_index()
    products["change_pct"] = [pct_change(r, p) for r, p in zip(products["revenue"], products["prev_revenue"])]
    top_products = products.sort_values("revenue", ascending=False).head(top_n).reset_index(drop=True)
    top_products[["revenue", "prev_revenue"]] = top_products[["revenue", "prev_revenue"]].round(2)

    # Categories
    cc = done_cur.groupby("category")["revenue"].sum().rename("revenue")
    cp = done_prev.groupby("category")["revenue"].sum().rename("prev_revenue")
    categories = pd.concat([cc, cp], axis=1).fillna(0).reset_index().rename(columns={"index": "category"})
    categories["change"] = categories["revenue"] - categories["prev_revenue"]
    categories["change_pct"] = [pct_change(r, p) for r, p in zip(categories["revenue"], categories["prev_revenue"])]
    total = categories["revenue"].sum()
    categories["share"] = categories["revenue"] / total * 100 if total else 0
    categories = categories.sort_values("revenue", ascending=False).reset_index(drop=True)
    categories[["revenue", "prev_revenue", "change"]] = categories[["revenue", "prev_revenue", "change"]].round(2)

    # Markets
    mc = done_cur.groupby(["country", "currency"]).agg(orders=("order_id", "nunique"), revenue=("revenue", "sum"))
    mp = done_prev.groupby(["country", "currency"]).agg(prev_revenue=("revenue", "sum"))
    markets = mc.join(mp, how="outer").fillna(0).reset_index()
    markets["change_pct"] = [pct_change(r, p) for r, p in zip(markets["revenue"], markets["prev_revenue"])]
    markets["share"] = markets["revenue"] / total * 100 if total else 0
    markets = markets.sort_values("revenue", ascending=False).reset_index(drop=True)
    markets[["revenue", "prev_revenue"]] = markets[["revenue", "prev_revenue"]].round(2)

    period_days = [d for d in fx.index if period.start <= d <= period.end]
    fx_rates = {c: round(float(fx.loc[period_days, c].mean()), 4) for c in fx.columns} if len(fx.columns) else {}

    return WeeklyMetrics(store_name, currency, period, kpis, daily, top_products, categories, markets, fx_rates)


# ---------------------------------------------------------------------------
# Formatting helpers shared by the summary, PDF, Excel and email
# ---------------------------------------------------------------------------
CURRENCY_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "CAD": "C$"}


def fmt_money(v: float, currency: str = "USD", decimals: int = 0) -> str:
    sym = CURRENCY_SYMBOLS.get(currency, currency + " ")
    return f"-{sym}{abs(v):,.{decimals}f}" if v < 0 else f"{sym}{v:,.{decimals}f}"


def fmt_value(kpi: Kpi, currency: str, which: str = "current") -> str:
    v = getattr(kpi, which)
    if kpi.fmt == "money":
        return fmt_money(v, currency)
    if kpi.fmt == "money2":
        return fmt_money(v, currency, 2)
    if kpi.fmt == "pct":
        return f"{v:.1f}%"
    return f"{int(v):,}"


def fmt_change(kpi: Kpi) -> str:
    if kpi.fmt == "pct":
        pts = kpi.change_pts or 0.0
        return f"{pts:+.1f} pts"
    ch = kpi.change_pct
    return "n/a" if ch is None else f"{ch:+.1f}%"


def fmt_pct(v: float | None) -> str:
    return "new" if v is None else f"{v:+.1f}%"


def metrics_to_facts(m: WeeklyMetrics) -> dict[str, Any]:
    """A compact, JSON-serializable fact sheet: the *only* numbers the AI summary may use."""
    cur, n = m.currency, m.period.noun  # keys read "this_week" / "this_month" so the wording matches the data
    facts: dict[str, Any] = {
        "store": m.store_name,
        f"report_{n}": m.period.label,
        f"comparison_{n}": m.period.prev_label,
        "currency": cur,
        "kpis": {},
        "daily_revenue": [],
        "top_products": [],
        "categories": [],
        "markets": [],
        "fx_rates_avg_per_1_" + cur: m.fx_rates,
    }
    for k in m.kpis.values():
        facts["kpis"][k.key] = {
            "label": k.label,
            f"this_{n}": fmt_value(k, cur),
            f"last_{n}": fmt_value(k, cur, "previous"),
            "change": fmt_change(k),
        }
    best = m.daily.loc[m.daily["revenue"].idxmax()]
    facts["best_day"] = {"day": f"{pd.Timestamp(best['date']):%A %b %d}", "revenue": fmt_money(best["revenue"], cur)}
    for _, r in m.daily.iterrows():
        facts["daily_revenue"].append({"day": f"{pd.Timestamp(r['date']):%a %b %d}",
                                       "revenue": fmt_money(r["revenue"], cur),
                                       f"same_day_last_{n}": fmt_money(r["prev_revenue"], cur)})
    for i, r in m.top_products.iterrows():
        facts["top_products"].append({"rank": i + 1, "product": r["product"], "category": r["category"],
                                      "units": int(r["units"]), "revenue": fmt_money(r["revenue"], cur),
                                      f"change_vs_last_{n}": fmt_pct(r["change_pct"])})
    for _, r in m.categories.iterrows():
        facts["categories"].append({"category": r["category"], "revenue": fmt_money(r["revenue"], cur),
                                    f"last_{n}": fmt_money(r["prev_revenue"], cur),
                                    "change": fmt_money(r["change"], cur), "change_pct": fmt_pct(r["change_pct"]),
                                    "share_of_revenue": f"{r['share']:.1f}%"})
    for _, r in m.markets.iterrows():
        facts["markets"].append({"country": r["country"], "currency": r["currency"], "orders": int(r["orders"]),
                                 "revenue": fmt_money(r["revenue"], cur), "change_pct": fmt_pct(r["change_pct"]),
                                 "share_of_revenue": f"{r['share']:.1f}%"})
    return facts
