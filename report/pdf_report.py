"""Build the PDF report with ReportLab."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import matplotlib
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

from .metrics import Kpi, WeeklyMetrics, fmt_change, fmt_money, fmt_pct, fmt_value
from .summary import Summary

# DejaVu ships with matplotlib, so the same fonts (with €, £, ▲, ▼) exist on every machine.
_FONT_DIR = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
pdfmetrics.registerFont(TTFont("DejaVu", str(_FONT_DIR / "DejaVuSans.ttf")))
pdfmetrics.registerFont(TTFont("DejaVu-Bold", str(_FONT_DIR / "DejaVuSans-Bold.ttf")))
pdfmetrics.registerFontFamily("DejaVu", normal="DejaVu", bold="DejaVu-Bold")

INK = colors.HexColor("#191919")
INK_2 = colors.HexColor("#666666")
HAIR = colors.HexColor("#e7e7e7")
PANEL = colors.HexColor("#f4f8fd")
ACCENT = colors.HexColor("#257de0")
GOOD = colors.HexColor("#006c10")
BAD = colors.HexColor("#c22f30")
HEADER_BG = colors.HexColor("#0e3d7e")

S = {
    "h1": ParagraphStyle("h1", fontName="DejaVu-Bold", fontSize=18, leading=22, textColor=colors.white),
    "h1sub": ParagraphStyle("h1sub", fontName="DejaVu", fontSize=10, leading=13, textColor=colors.HexColor("#cce3fd")),
    "h2": ParagraphStyle("h2", fontName="DejaVu-Bold", fontSize=12.5, leading=16, textColor=INK, spaceBefore=10,
                         spaceAfter=6),
    "body": ParagraphStyle("body", fontName="DejaVu", fontSize=9.5, leading=13.5, textColor=INK),
    "lead": ParagraphStyle("lead", fontName="DejaVu-Bold", fontSize=11, leading=15, textColor=INK, spaceAfter=4),
    "bullet": ParagraphStyle("bullet", fontName="DejaVu", fontSize=9.5, leading=13.5, textColor=INK, leftIndent=12,
                             bulletIndent=2, spaceAfter=2),
    "small": ParagraphStyle("small", fontName="DejaVu", fontSize=7.5, leading=10, textColor=INK_2),
    "tag": ParagraphStyle("tag", fontName="DejaVu-Bold", fontSize=7.5, leading=10, textColor=ACCENT),
    "kpi_label": ParagraphStyle("kpil", fontName="DejaVu", fontSize=8, leading=10, textColor=INK_2),
    "kpi_value": ParagraphStyle("kpiv", fontName="DejaVu-Bold", fontSize=15, leading=19, textColor=INK),
    "kpi_delta": ParagraphStyle("kpid", fontName="DejaVu", fontSize=8, leading=10, textColor=INK_2),
    "cell": ParagraphStyle("cell", fontName="DejaVu", fontSize=8.5, leading=11, textColor=INK, alignment=TA_LEFT),
}


def _esc(s: str) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _delta_markup(kpi: Kpi, vs: str = "vs last wk") -> str:
    """Arrow + signed change + 'vs last week' -- direction is never shown by color alone."""
    change = kpi.change_pts if kpi.fmt == "pct" else kpi.change_pct
    if change is None or abs(change) < 0.05:
        return f'<font color="#666666">● {fmt_change(kpi)} {vs}</font>'
    up = change > 0
    good = up == kpi.higher_is_better
    color = "#006c10" if good else "#c22f30"
    return f'<font color="{color}">{"▲" if up else "▼"} {fmt_change(kpi)}</font> <font color="#666666">{vs}</font>'


def _kpi_tile(kpi: Kpi, currency: str, period) -> list:
    return [
        Paragraph(_esc(kpi.label).upper(), S["kpi_label"]),
        Paragraph(fmt_value(kpi, currency), S["kpi_value"]),
        Paragraph(_delta_markup(kpi, period.vs_last_short), S["kpi_delta"]),
        Paragraph(f"{period.last_col}: {fmt_value(kpi, currency, 'previous')}", S["small"]),
    ]


def _tile_grid(tiles: list[list], width: float) -> Table:
    cols = 4
    rows = [tiles[i:i + cols] for i in range(0, len(tiles), cols)]
    rows[-1] += [""] * (cols - len(rows[-1]))
    t = Table(rows, colWidths=[width / cols] * cols)
    t.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOX", (0, 0), (-1, -1), 0.6, HAIR),
        ("INNERGRID", (0, 0), (-1, -1), 0.6, HAIR),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    return t


def _data_table(header: list[str], rows: list[list], col_widths: list[float], num_cols: set[int]) -> Table:
    data = [header] + rows
    t = Table(data, colWidths=col_widths, repeatRows=1)
    style = [
        ("FONT", (0, 0), (-1, 0), "DejaVu-Bold", 8),
        ("FONT", (0, 1), (-1, -1), "DejaVu", 8.5),
        ("TEXTCOLOR", (0, 0), (-1, 0), INK_2),
        ("TEXTCOLOR", (0, 1), (-1, -1), INK),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.HexColor("#c2c2c2")),
        ("LINEBELOW", (0, 1), (-1, -1), 0.4, HAIR),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]
    for c in num_cols:
        style.append(("ALIGN", (c, 0), (c, -1), "RIGHT"))
    t.setStyle(TableStyle(style))
    return t


def _scaled_image(path: Path, width: float) -> Image:
    img = Image(str(path))
    ratio = img.imageHeight / img.imageWidth
    img.drawWidth, img.drawHeight = width, width * ratio
    return img


def build_pdf(m: WeeklyMetrics, summary: Summary, charts: dict[str, Path], path: Path,
              generated_at: datetime | None = None, flags: list[str] | None = None) -> Path:
    generated_at = generated_at or datetime.now()
    cur, p = m.currency, m.period
    doc = SimpleDocTemplate(str(path), pagesize=LETTER, leftMargin=0.6 * inch, rightMargin=0.6 * inch,
                            topMargin=0.5 * inch, bottomMargin=0.6 * inch,
                            title=f"{m.store_name} - {p.cadence} Business Report - {p.label}",
                            author=m.store_name)
    W = doc.width
    story: list = []

    # Header band
    header = Table([[Paragraph(f"{_esc(m.store_name)} · {p.cadence} Business Report", S["h1"])],
                    [Paragraph(f"{p.heading} &nbsp;·&nbsp; compared with "
                               f"{p.prev_label} &nbsp;·&nbsp; "
                               f"all amounts in {cur}", S["h1sub"])]],
                   colWidths=[W])
    header.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), HEADER_BG),
                                ("LEFTPADDING", (0, 0), (-1, -1), 14),
                                ("TOPPADDING", (0, 0), (0, 0), 12),
                                ("BOTTOMPADDING", (0, -1), (-1, -1), 12)]))
    story += [header, Spacer(1, 12)]

    # Threshold callout ("heads up"): the report still goes out, with the crossed rules on top.
    if flags:
        rows = [[Paragraph('<font color="#c22f30">HEADS UP · ALERT THRESHOLDS CROSSED</font>', S["tag"])]]
        rows += [[Paragraph(_esc(f), S["bullet"], bulletText="•")] for f in flags]
        callout = Table(rows, colWidths=[W])
        callout.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fdf3f3")),
                                     ("LINEBEFORE", (0, 0), (0, -1), 3, colors.HexColor("#dc3c3d")),
                                     ("LEFTPADDING", (0, 0), (-1, -1), 12),
                                     ("TOPPADDING", (0, 0), (0, 0), 8),
                                     ("BOTTOMPADDING", (0, -1), (-1, -1), 8)]))
        story += [callout, Spacer(1, 10)]

    # Summary panel
    tag = ("AI SUMMARY · written by Claude from the numbers in this report; every figure is checked against them"
           if summary.source == "ai" else f"AUTOMATED SUMMARY · {_esc(summary.note)}")
    panel_rows = [[Paragraph(tag, S["tag"])], [Paragraph(_esc(summary.headline), S["lead"])]]
    panel_rows += [[Paragraph(_esc(b), S["bullet"], bulletText="•")] for b in summary.bullets]
    panel = Table(panel_rows, colWidths=[W])
    panel.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), PANEL),
                               ("LINEBEFORE", (0, 0), (0, -1), 3, ACCENT),
                               ("LEFTPADDING", (0, 0), (-1, -1), 12),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                               ("TOPPADDING", (0, 0), (0, 0), 10),
                               ("BOTTOMPADDING", (0, -1), (-1, -1), 10),
                               ("TOPPADDING", (0, 1), (-1, -1), 2),
                               ("BOTTOMPADDING", (0, 0), (-1, -2), 2)]))
    story += [panel, Spacer(1, 12)]

    # KPI tiles
    k = m.kpis
    tiles = [_kpi_tile(k[key], cur, p) for key in ("revenue", "orders", "aov", "units",
                                                "customers", "new_customers", "refund_rate")]
    best = m.daily.loc[m.daily["revenue"].idxmax()]
    tiles.append([Paragraph("BEST DAY", S["kpi_label"]),
                  Paragraph(f"{best['date']:%a %b %d}", S["kpi_value"]),
                  Paragraph(f"{fmt_money(best['revenue'], cur)} revenue", S["kpi_delta"]),
                  Paragraph(f"{int(best['orders'])} orders", S["small"])])
    story += [_tile_grid(tiles, W), Spacer(1, 10)]

    story.append(_scaled_image(charts["daily"], W * 0.9))

    rows = [[r["country"], r["currency"], f"{int(r['orders']):,}", fmt_money(r["revenue"], cur),
             fmt_pct(r["change_pct"]), f"{r['share']:.1f}%"] for _, r in m.markets.iterrows()]
    story.append(KeepTogether([
        Paragraph("Markets", S["h2"]),
        _data_table(["Country", "Paid in", "Orders", f"Revenue ({cur})", "Change", "Share"], rows,
                    [1.6 * inch] + [(W - 1.6 * inch) / 5] * 5, {2, 3, 4, 5})]))

    # Page 2: products and categories
    story.append(PageBreak())
    story.append(Paragraph("Top products", S["h2"]))
    story.append(_scaled_image(charts["products"], W * 0.85))
    rows = [[str(i + 1), Paragraph(_esc(r["product"]), S["cell"]), r["category"], f"{int(r['units']):,}",
             fmt_money(r["revenue"], cur), fmt_money(r["prev_revenue"], cur), fmt_pct(r["change_pct"])]
            for i, r in m.top_products.iterrows()]
    story.append(_data_table(["#", "Product", "Category", "Units", "Revenue", p.last_col, "Change"], rows,
                             [0.3 * inch, 2.35 * inch, 1.05 * inch, 0.6 * inch, 0.95 * inch, 0.95 * inch,
                              W - 6.2 * inch], {3, 4, 5, 6}))

    cat_block = [Paragraph("Categories", S["h2"]), _scaled_image(charts["categories"], W * 0.85)]
    rows = [[r["category"], fmt_money(r["revenue"], cur), fmt_money(r["prev_revenue"], cur),
             fmt_money(r["change"], cur), fmt_pct(r["change_pct"]), f"{r['share']:.1f}%"]
            for _, r in m.categories.iterrows()]
    cat_block.append(_data_table(["Category", "Revenue", p.last_col, "Change", "Change %", "Share"], rows,
                                 [1.6 * inch] + [(W - 1.6 * inch) / 5] * 5, {1, 2, 3, 4, 5}))
    story += [Spacer(1, 4), KeepTogether(cat_block)]

    fx = ", ".join(f"1 {cur} = {v:.4f} {c}" for c, v in sorted(m.fx_rates.items())) or "no conversion needed"
    story += [Spacer(1, 14), Paragraph(
        f"<b>Method.</b> Revenue counts completed orders only (refunds excluded), converted to {cur} at each "
        f"order date's ECB reference rate from the Frankfurter API (weekends use the last published rate). "
        f"Average rates this {p.noun}: {fx}. {p.method_note} "
        f"Generated {generated_at:%Y-%m-%d %H:%M} by the automated {p.cadence.lower()} report pipeline.",
        S["small"])]

    def footer(canvas, doc_):
        canvas.saveState()
        canvas.setFont("DejaVu", 7.5)
        canvas.setFillColor(INK_2)
        canvas.drawString(doc_.leftMargin, 0.35 * inch, f"{m.store_name} · {p.cadence} Business Report · {p.label}")
        canvas.drawRightString(doc_.leftMargin + doc_.width, 0.35 * inch, f"Page {doc_.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return path
