"""Rebuild the showcase files in samples/: PDF, Excel, email screenshots (report + alert).

    python scripts/build_samples.py                  # weekly report, alert, heads-up and monthly report
    python scripts/build_samples.py --only monthly   # just the monthly report
    python scripts/build_samples.py --only heads-up  # just the threshold ("heads up") example

Uses a fixed dataset (seed 42, data through 2026-12-07) and reports on the week ending
2026-12-06 and the month of November 2026. Set ANTHROPIC_API_KEY (or run `ant auth login`) first so the sample shows the
AI-written summary; without credentials the automated fallback summary is used.
Screenshots need Chrome or Edge installed (run headless).
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import replace
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402  (installed with matplotlib)

from report.config import Config  # noqa: E402
from report.data_sources import ReportPeriod  # noqa: E402
from report.main import run  # noqa: E402
from scripts.generate_sample_data import generate  # noqa: E402

SAMPLES = ROOT / "samples"
WEEK_ENDING = date(2026, 12, 6)

BROWSERS = [
    shutil.which("chrome"), shutil.which("google-chrome"), shutil.which("chromium"), shutil.which("msedge"),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]


def screenshot(html: Path, png: Path, width: int = 760, height: int = 2200) -> bool:
    browser = next((b for b in BROWSERS if b and Path(b).exists()), None)
    if not browser:
        print("  ! no Chrome/Edge found; skipping screenshot", png.name)
        return False
    with tempfile.TemporaryDirectory() as profile:
        subprocess.run([browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--user-data-dir={profile}",
                        "--force-device-scale-factor=2", f"--window-size={width},{height}",
                        f"--screenshot={png}", html.resolve().as_uri()],
                       check=True, capture_output=True, timeout=120)
    # Trim the empty page background below the email.
    img = Image.open(png).convert("RGB")
    bg = img.getpixel((img.width - 1, img.height - 1))
    px = img.load()
    bottom = img.height
    while bottom > 1 and all(px[x, bottom - 1] == bg for x in range(0, img.width, 4)):
        bottom -= 1
    img.crop((0, 0, img.width, min(img.height, bottom + 40))).save(png, optimize=True)
    return True


def monthly_samples(cfg: Config, work: Path) -> None:
    r = run(replace(cfg, output_dir=work / "monthly"), ReportPeriod.month(2026, 11))
    if not r.ok:
        sys.exit(f"monthly sample run failed: {r.error}")
    out = Path(r.files["charts"])
    shutil.copy(r.files["pdf"], SAMPLES / "sample_monthly_report.pdf")
    shutil.copy(out / "slack_message.json", SAMPLES / "sample_slack_message.json")
    screenshot(out / "report_email_preview.html", SAMPLES / "email_monthly_report_screenshot.png")
    print(f"  monthly summary source: {r.summary_source}")


# The sample year has no week that crosses the default thresholds (revenue -20%, orders -25%), so the
# heads-up example uses the year's biggest drop with thresholds a client might pick. The box prints
# the threshold it used, so the sample stays honest.
HEADS_UP_WEEK = date(2026, 9, 6)


def heads_up_samples(cfg: Config, work: Path) -> None:
    r = run(replace(cfg, output_dir=work / "heads-up", alert_revenue_drop_pct=15, alert_orders_drop_pct=10),
            ReportPeriod.ending(HEADS_UP_WEEK))
    if not r.ok or not r.flags:
        sys.exit(f"heads-up sample did not flag anything: {r.error or r.flags}")
    out = Path(r.files["charts"])
    shutil.copy(out / "report_email.eml", SAMPLES / "sample_heads_up_email.eml")
    screenshot(out / "report_email_preview.html", SAMPLES / "email_heads_up_screenshot.png")
    print(f"  heads-up flags: {r.flags}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["all", "weekly", "monthly", "heads-up"], default="all")
    only = ap.parse_args().only
    work = Path(tempfile.mkdtemp(prefix="weekly-report-samples-"))
    db = work / "store.db"
    generate(db, end=date(2026, 12, 7), seed=42)
    cfg = replace(Config(), db_path=db, output_dir=work / "out", email_enabled=False,
                  email_to=["team@northwind-outdoor.example"], alert_to=["ops@northwind-outdoor.example"],
                  email_from="reports@northwind-outdoor.example")
    period = ReportPeriod.ending(WEEK_ENDING)
    SAMPLES.mkdir(exist_ok=True)

    if only in ("all", "monthly"):
        monthly_samples(cfg, work)
    if only in ("all", "heads-up"):
        heads_up_samples(cfg, work)
    if only in ("monthly", "heads-up"):
        shutil.rmtree(work, ignore_errors=True)
        return

    ok = run(cfg, period)
    if not ok.ok:
        sys.exit(f"sample run failed: {ok.error}")
    out = Path(ok.files["charts"])
    shutil.copy(ok.files["pdf"], SAMPLES / "sample_report.pdf")
    shutil.copy(ok.files["xlsx"], SAMPLES / "sample_report.xlsx")
    shutil.copy(out / "report_email.eml", SAMPLES / "sample_report_email.eml")
    screenshot(out / "report_email_preview.html", SAMPLES / "email_report_screenshot.png")
    print(f"  report summary source: {ok.summary_source}")

    # Alert path: exchange-rate API unreachable
    bad = replace(cfg, fx_api_url="http://127.0.0.1:9/unreachable", fx_timeout_s=3, output_dir=work / "alert")
    alert = run(bad, period)
    assert not alert.ok
    shutil.copy(Path(alert.files["alert_preview"]).with_name("alert_email.eml"), SAMPLES / "sample_alert_email.eml")
    screenshot(Path(alert.files["alert_preview"]), SAMPLES / "email_alert_screenshot.png", height=900)

    shutil.rmtree(work, ignore_errors=True)
    print("Samples written to", SAMPLES)
    for p in sorted(SAMPLES.iterdir()):
        print(f"  {p.name:32} {p.stat().st_size / 1024:8.1f} KB")


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    main()
