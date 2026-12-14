"""Static PNG charts for the PDF, spreadsheet and email.

Palette and styling follow one small system so the three charts read together:
this period = blue, the previous one = light blue (same hue, receding), and the period-over-period
change uses a blue (up) / red (down) diverging pair. Grid and axes are recessive;
text stays in neutral inks, never the series color.
"""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # headless: Lambda / CI have no display
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter

from .metrics import CURRENCY_SYMBOLS, WeeklyMetrics, fmt_money

BLUE = "#257de0"
BLUE_LIGHT = "#9dc8f7"
RED = "#dc3c3d"
INK = "#191919"
INK_2 = "#666666"
GRID = "#e7e7e7"
AXIS = "#c2c2c2"

plt.rcParams.update({
    "font.family": "DejaVu Sans",  # ships with matplotlib, matches the PDF font
    "font.size": 9.5,
    "axes.edgecolor": AXIS,
    "axes.labelcolor": INK_2,
    "axes.titlecolor": INK,
    "axes.titleweight": "bold",
    "axes.titlesize": 12,
    "axes.titlelocation": "left",
    "axes.spines.top": False,
    "axes.spines.right": False,
    "xtick.color": INK_2,
    "ytick.color": INK_2,
    "legend.frameon": False,
    "legend.labelcolor": INK_2,
    "savefig.dpi": 200,
    "savefig.bbox": "tight",
    "savefig.facecolor": "white",
})


def _money_axis(currency: str, compact: bool = True) -> FuncFormatter:
    sym = CURRENCY_SYMBOLS.get(currency, "")

    def f(v, _):
        if compact and abs(v) >= 1000:
            return f"{'-' if v < 0 else ''}{sym}{abs(v) / 1000:,.0f}k"
        return f"{'-' if v < 0 else ''}{sym}{abs(v):,.0f}"

    return FuncFormatter(f)


def daily_revenue_chart(m: WeeklyMetrics, path: Path) -> Path:
    d, p = m.daily, m.period
    fig, ax = plt.subplots(figsize=(7.2, 2.3))
    x = range(len(d))
    w = 0.38
    edge = 1 if len(d) <= 7 else 0.4
    ax.bar([i - w / 2 for i in x], d["prev_revenue"], width=w, color=BLUE_LIGHT, label=p.last_col,
           edgecolor="white", linewidth=edge)
    ax.bar([i + w / 2 for i in x], d["revenue"], width=w, color=BLUE, label=p.this_col,
           edgecolor="white", linewidth=edge)
    if len(d) <= 7:
        ax.set_xticks(list(x), [f"{wd}\n{dt:%b %d}" for wd, dt in zip(d["weekday"], d["date"])])
    else:  # a month: day numbers, with the month under the 1st
        ax.set_xticks(list(x), [f"{dt.day}" + (f"\n{dt:%b}" if dt.day == 1 else "") for dt in d["date"]],
                      fontsize=7.5)
    ax.yaxis.set_major_formatter(_money_axis(m.currency))
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(axis="both", length=0)
    ax.set_title(f"Daily revenue vs. same day last {p.noun}", pad=22)
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.0), ncol=2, fontsize=9, handlelength=1, borderaxespad=0.2)
    fig.savefig(path)
    plt.close(fig)
    return path


def top_products_chart(m: WeeklyMetrics, path: Path) -> Path:
    tp = m.top_products.iloc[::-1]  # largest on top
    fig, ax = plt.subplots(figsize=(7.2, 0.4 * len(tp) + 0.7))
    bars = ax.barh(tp["product"], tp["revenue"], color=BLUE, height=0.55)
    xmax = float(tp["revenue"].max()) if len(tp) else 1
    for bar, rev, units in zip(bars, tp["revenue"], tp["units"]):
        ax.text(bar.get_width() + xmax * 0.01, bar.get_y() + bar.get_height() / 2,
                f"{fmt_money(rev, m.currency)}  ·  {int(units)} units", va="center", fontsize=9, color=INK)
    ax.set_xlim(0, xmax * 1.32)
    ax.xaxis.set_visible(False)
    ax.spines["bottom"].set_visible(False)
    ax.tick_params(axis="y", length=0, labelcolor=INK)
    ax.set_title(f"Top {len(tp)} products by revenue")
    fig.savefig(path)
    plt.close(fig)
    return path


def category_change_chart(m: WeeklyMetrics, path: Path) -> Path:
    c = m.categories.sort_values("change")
    colors = [BLUE if v >= 0 else RED for v in c["change"]]
    fig, ax = plt.subplots(figsize=(7.2, 0.36 * len(c) + 0.9))
    bars = ax.barh(c["category"], c["change"], color=colors, height=0.55)
    span = max(float(c["change"].abs().max()), 1.0)
    for bar, ch, pct in zip(bars, c["change"], c["change_pct"]):
        label = f"{fmt_money(ch, m.currency)}" + ("" if pct is None else f" ({pct:+.0f}%)")
        x = bar.get_width()
        ax.text(x + (span * 0.02 if ch >= 0 else -span * 0.02), bar.get_y() + bar.get_height() / 2, label,
                va="center", ha="left" if ch >= 0 else "right", fontsize=9, color=INK)
    ax.axvline(0, color=AXIS, linewidth=1)
    ax.set_xlim(-span * 1.6 if (c["change"] < 0).any() else -span * 0.05, span * 1.6)
    ax.xaxis.set_major_formatter(_money_axis(m.currency))
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.spines["left"].set_visible(False)
    ax.tick_params(axis="both", length=0)
    ax.tick_params(axis="y", labelcolor=INK)
    ax.set_title(f"Revenue change by category {m.period.vs_last}")
    fig.savefig(path)
    plt.close(fig)
    return path


def build_charts(m: WeeklyMetrics, out_dir: Path) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    return {
        "daily": daily_revenue_chart(m, out_dir / "daily_revenue.png"),
        "products": top_products_chart(m, out_dir / "top_products.png"),
        "categories": category_change_chart(m, out_dir / "category_change.png"),
    }
