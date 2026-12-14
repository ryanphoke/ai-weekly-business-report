"""Business-threshold rules ("revenue down 20% vs last week").

These are not failures: the numbers are trustworthy, they are just worth a look. The report
still goes out, with the crossed rules in a "heads up" callout at the top of the email and
PDF, a "[Heads up]" subject prefix, and a Slack message when Slack is configured.
"""
from __future__ import annotations

from .metrics import WeeklyMetrics, fmt_value


def check_thresholds(m: WeeklyMetrics, revenue_drop_pct: float | None = None,
                     orders_drop_pct: float | None = None, refund_rate_max: float | None = None) -> list[str]:
    """Plain-English sentences for every rule the period crossed (empty list = all clear).

    Every number in a message comes straight from the KPIs or the configured threshold.
    """
    cur, k, p = m.currency, m.kpis, m.period
    flags: list[str] = []

    def drop(key: str, limit: float | None, what: str) -> None:
        kpi = k[key]
        ch = kpi.change_pct
        if limit is None or ch is None or ch > -limit:
            return
        flags.append(f"{what} fell {abs(ch):.1f}% {p.vs_last} ({fmt_value(kpi, cur)} vs "
                     f"{fmt_value(kpi, cur, 'previous')}); the alert threshold is a {limit:g}% drop.")

    drop("revenue", revenue_drop_pct, "Revenue")
    drop("orders", orders_drop_pct, "Orders")

    rr = k["refund_rate"]
    if refund_rate_max is not None and rr.current > refund_rate_max:
        flags.append(f"Refund rate was {fmt_value(rr, cur)} this {p.noun}, above the {refund_rate_max:g}% limit "
                     f"({fmt_value(rr, cur, 'previous')} last {p.noun}).")
    return flags
