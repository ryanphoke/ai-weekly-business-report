"""Build the Excel workbook with openpyxl: an overview sheet plus one sheet per table."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .metrics import WeeklyMetrics
from .summary import Summary

HEADER_FILL = PatternFill("solid", fgColor="0E3D7E")
HEADER_FONT = Font(bold=True, color="FFFFFF")
TITLE_FONT = Font(bold=True, size=16, color="0E3D7E")
MUTED = Font(color="666666", size=9)
THIN = Border(bottom=Side(style="thin", color="E7E7E7"))
MONEY = '"$"#,##0.00;-"$"#,##0.00'
MONEY0 = '"$"#,##0;-"$"#,##0'
PCT = '+0.0%;-0.0%;0.0%'


def _money_formats(currency: str) -> tuple[str, str]:
    sym = {"USD": "$", "EUR": "€", "GBP": "£", "CAD": "C$"}.get(currency, currency + " ")
    return f'"{sym}"#,##0.00;-"{sym}"#,##0.00', f'"{sym}"#,##0;-"{sym}"#,##0'


def _write_table(ws, df: pd.DataFrame, start_row: int = 1, formats: dict[str, str] | None = None) -> None:
    formats = formats or {}
    for j, col in enumerate(df.columns, start=1):
        c = ws.cell(row=start_row, column=j, value=col)
        c.fill, c.font = HEADER_FILL, HEADER_FONT
        c.alignment = Alignment(horizontal="center")
    for i, row in enumerate(df.itertuples(index=False), start=start_row + 1):
        for j, (col, v) in enumerate(zip(df.columns, row), start=1):
            if isinstance(v, float) and pd.isna(v):
                v = None
            c = ws.cell(row=i, column=j, value=v)
            c.border = THIN
            if col in formats:
                c.number_format = formats[col]
    for j, col in enumerate(df.columns, start=1):
        width = max([len(str(col))] + [len(str(v)) for v in df[col].head(200)]) + 3
        ws.column_dimensions[get_column_letter(j)].width = min(max(width, 10), 42)
    ws.freeze_panes = ws.cell(row=start_row + 1, column=1)
    ws.auto_filter.ref = f"A{start_row}:{get_column_letter(len(df.columns))}{start_row + len(df)}"


def build_excel(m: WeeklyMetrics, summary: Summary, charts: dict[str, Path], lines: pd.DataFrame,
                path: Path) -> Path:
    money, money0 = _money_formats(m.currency)
    wb = Workbook()

    # --- Overview -----------------------------------------------------------
    ws = wb.active
    ws.title = "Overview"
    ws["A1"] = f"{m.store_name} · Weekly Business Report"
    ws["A1"].font = TITLE_FONT
    ws["A2"] = f"Week of {m.period.label} (vs. {m.period.prev_start:%b %d} - {m.period.prev_end:%b %d}); amounts in {m.currency}"
    ws["A2"].font = MUTED
    ws["A4"] = "AI summary" if summary.source == "ai" else "Automated summary"
    ws["A4"].font = Font(bold=True, color="257DE0")
    if summary.note:
        ws["B4"] = summary.note
        ws["B4"].font = MUTED
    ws["A5"] = summary.headline
    ws["A5"].font = Font(bold=True, size=11)
    ws["A5"].alignment = Alignment(wrap_text=True, vertical="top")
    ws.merge_cells("A5:F5")
    ws.row_dimensions[5].height = 48
    r = 6
    for b in summary.bullets:
        ws.cell(row=r, column=1, value=f"• {b}").alignment = Alignment(wrap_text=True, vertical="top")
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=6)
        ws.row_dimensions[r].height = 32
        r += 1

    r += 1
    for j, h in enumerate(["Metric", "This week", "Last week", "Change"], start=1):
        c = ws.cell(row=r, column=j, value=h)
        c.fill, c.font = HEADER_FILL, HEADER_FONT
    for k in m.kpis.values():
        r += 1
        ws.cell(row=r, column=1, value=k.label)
        fmt = {"money": money0, "money2": money, "int": "#,##0", "pct": "0.0"}[k.fmt]
        cur_cell = ws.cell(row=r, column=2, value=k.current)
        prev_cell = ws.cell(row=r, column=3, value=k.previous)
        cur_cell.number_format = prev_cell.number_format = fmt
        if k.fmt == "pct":
            ws.cell(row=r, column=1, value=k.label + " (%)")
            ch = ws.cell(row=r, column=4, value=f"=B{r}-C{r}")  # percentage points
            ch.number_format = '+0.0" pts";-0.0" pts"'
        else:
            ch = ws.cell(row=r, column=4, value=f'=IF(C{r}=0,"n/a",B{r}/C{r}-1)')  # live formula
            ch.number_format = PCT
        for j in range(1, 5):
            ws.cell(row=r, column=j).border = THIN
    ws.column_dimensions["A"].width = 24
    for col in "BCDEF":
        ws.column_dimensions[col].width = 16

    anchor_row = r + 3
    for key in ("daily", "products", "categories"):
        img = XLImage(str(charts[key]))
        scale = 620 / img.width
        img.width, img.height = int(img.width * scale), int(img.height * scale)
        ws.add_image(img, f"A{anchor_row}")
        anchor_row += int(img.height / 20) + 2

    # --- Detail sheets --------------------------------------------------------
    daily = m.daily.copy()
    daily["date"] = pd.to_datetime(daily["date"])
    daily = daily.rename(columns={"date": "Date", "weekday": "Day", "revenue": "Revenue",
                                  "prev_revenue": "Same day last week", "orders": "Orders",
                                  "prev_orders": "Orders last week"})
    ws = wb.create_sheet("Daily")
    _write_table(ws, daily, formats={"Date": "yyyy-mm-dd", "Revenue": money, "Same day last week": money})

    tp = m.top_products.copy()
    tp["change_pct"] = tp["change_pct"].astype(float) / 100
    tp = tp.rename(columns={"product": "Product", "category": "Category", "units": "Units",
                            "revenue": "Revenue", "prev_revenue": "Last week", "change_pct": "Change"})
    ws = wb.create_sheet("Top Products")
    _write_table(ws, tp, formats={"Revenue": money, "Last week": money, "Change": PCT})

    cats = m.categories.copy()
    cats["change_pct"] = cats["change_pct"].astype(float) / 100
    cats["share"] = cats["share"] / 100
    cats = cats.rename(columns={"category": "Category", "revenue": "Revenue", "prev_revenue": "Last week",
                                "change": "Change", "change_pct": "Change %", "share": "Share"})
    ws = wb.create_sheet("Categories")
    _write_table(ws, cats, formats={"Revenue": money, "Last week": money, "Change": money, "Change %": PCT,
                                    "Share": "0.0%"})

    mk = m.markets.copy()
    mk["change_pct"] = mk["change_pct"].astype(float) / 100
    mk["share"] = mk["share"] / 100
    mk = mk.rename(columns={"country": "Country", "currency": "Paid in", "orders": "Orders",
                            "revenue": f"Revenue ({m.currency})", "prev_revenue": "Last week",
                            "change_pct": "Change", "share": "Share"})
    ws = wb.create_sheet("Markets")
    _write_table(ws, mk, formats={f"Revenue ({m.currency})": money, "Last week": money, "Change": PCT,
                                  "Share": "0.0%"})

    ws = wb.create_sheet("FX Rates")
    fx = pd.DataFrame([{"Currency": c, f"Avg. units per 1 {m.currency}": v} for c, v in sorted(m.fx_rates.items())])
    if not fx.empty:
        _write_table(ws, fx, formats={f"Avg. units per 1 {m.currency}": "0.0000"})
    ws.cell(row=len(fx) + 3, column=1, value="Source: Frankfurter API (ECB reference rates)").font = MUTED

    raw = lines[(lines["order_date"] >= m.period.start) & (lines["order_date"] <= m.period.end)].copy()
    raw = raw[["order_id", "ordered_at", "status", "customer_id", "country", "currency", "sku", "product",
               "category", "quantity", "unit_price", "revenue"]].sort_values(["ordered_at", "order_id"])
    raw = raw.rename(columns={"unit_price": "unit_price_local", "revenue": f"line_total_{m.currency.lower()}"})
    ws = wb.create_sheet("Order Lines")
    _write_table(ws, raw, formats={"ordered_at": "yyyy-mm-dd hh:mm", "unit_price_local": "#,##0.00",
                                   f"line_total_{m.currency.lower()}": money})

    wb.save(path)
    return path
