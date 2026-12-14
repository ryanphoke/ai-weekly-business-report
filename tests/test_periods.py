"""Monthly reports: period maths, wording, file names, data checks and an end-to-end monthly run."""
from dataclasses import replace
from datetime import date

import pytest

from generate_sample_data import generate
from report import main as pipeline
from report.config import Config
from report.data_sources import DataSourceError, ReportPeriod, load_sales
from report.metrics import compute_metrics, metrics_to_facts


@pytest.mark.parametrize("year,month,start,end,prev_start,prev_end", [
    (2026, 11, date(2026, 11, 1), date(2026, 11, 30), date(2026, 10, 1), date(2026, 10, 31)),
    (2026, 1, date(2026, 1, 1), date(2026, 1, 31), date(2025, 12, 1), date(2025, 12, 31)),   # year rollover
    (2028, 3, date(2028, 3, 1), date(2028, 3, 31), date(2028, 2, 1), date(2028, 2, 29)),     # leap February
    (2026, 12, date(2026, 12, 1), date(2026, 12, 31), date(2026, 11, 1), date(2026, 11, 30)),
])
def test_month_and_previous_month(year, month, start, end, prev_start, prev_end):
    p = ReportPeriod.month(year, month)
    assert (p.start, p.end, p.prev_start, p.prev_end) == (start, end, prev_start, prev_end)
    assert len(p.days) == end.day


def test_last_full_month():
    assert ReportPeriod.last_full_month(date(2026, 12, 1)) == ReportPeriod.month(2026, 11)
    assert ReportPeriod.last_full_month(date(2026, 12, 31)) == ReportPeriod.month(2026, 11)
    assert ReportPeriod.last_full_month(date(2027, 1, 1)) == ReportPeriod.month(2026, 12)
    assert ReportPeriod.latest("week", date(2026, 12, 14)) == ReportPeriod.ending(date(2026, 12, 13))


def test_month_wording_and_file_names():
    p = ReportPeriod.month(2026, 11)
    assert (p.label, p.prev_label, p.heading) == ("November 2026", "October 2026", "November 2026")
    assert (p.cadence, p.this_col, p.last_col, p.vs_last) == ("Monthly", "This month", "Last month", "vs. last month")
    assert (p.slug, p.file_stem) == ("month-2026-11", "monthly_report_2026-11")
    w = ReportPeriod.ending(date(2026, 11, 15))
    assert (w.slug, w.file_stem, w.heading) == ("week-ending-2026-11-15", "weekly_report_2026-11-15",
                                                "Week of Nov 09 - Nov 15, 2026")


def test_bad_month_and_kind_are_rejected():
    with pytest.raises(ValueError, match="2026-13"):
        ReportPeriod.parse_month("2026-13")
    with pytest.raises(ValueError, match="like 2026-11"):
        ReportPeriod.parse_month("November")
    with pytest.raises(ValueError, match="unknown period kind"):
        ReportPeriod(date(2026, 11, 1), date(2026, 11, 30), kind="quarter")


@pytest.fixture(scope="session")
def long_db(tmp_path_factory):
    """Data from mid-August to Dec 1, so October and November are both complete."""
    db = tmp_path_factory.mktemp("long") / "store.db"
    generate(db, end=date(2026, 12, 1), days=110, seed=11)
    return db


@pytest.fixture
def month_cfg(long_db, tmp_path):
    return replace(Config(), db_path=long_db, output_dir=tmp_path / "out", email_enabled=False,
                   ai_summary_enabled=False, email_to=["team@example.com"], alert_to=["ops@example.com"])


def _offline_fx(monkeypatch):
    import pandas as pd

    def fx(api, base, currencies, period, **k):
        days = pd.date_range(period.prev_start, period.end, freq="D").date
        return pd.DataFrame({"CAD": 1.40, "EUR": 0.90, "GBP": 0.80}, index=pd.Index(days, name="date"))
    monkeypatch.setattr(pipeline, "fetch_fx_rates", fx)


def test_monthly_metrics_align_day_by_day(long_db, monkeypatch):
    p = ReportPeriod.month(2026, 11)
    lines = load_sales(long_db, p)
    lines["revenue"] = lines["quantity"] * lines["unit_price"]
    import pandas as pd
    m = compute_metrics(lines, pd.DataFrame(index=pd.Index(p.days)), p, "Test", "USD")
    assert len(m.daily) == 30
    assert m.daily["revenue"].sum() == pytest.approx(m.kpis["revenue"].current, abs=0.05)
    # October has 31 days; day 31 has no November partner, so 30 of them are compared
    assert m.daily["prev_revenue"].sum() <= m.kpis["revenue"].previous + 0.05
    facts = metrics_to_facts(m)
    assert facts["report_month"] == "November 2026" and facts["comparison_month"] == "October 2026"
    assert set(facts["kpis"]["revenue"]) == {"label", "this_month", "last_month", "change"}


def test_monthly_run_builds_monthly_files(month_cfg, monkeypatch):
    _offline_fx(monkeypatch)
    p = ReportPeriod.month(2026, 11)
    r = pipeline.run(month_cfg, p)
    assert r.ok, r.error
    out = month_cfg.output_dir / "month-2026-11"
    names = {f.name for f in out.iterdir()}
    assert {"monthly_report_2026-11.pdf", "monthly_report_2026-11.xlsx", "report_email.eml"} <= names
    eml = (out / "report_email.eml").read_text(errors="ignore")
    assert "Subject: Monthly report November 2026" in eml
    assert "vs last month" in eml
    assert r.period_slug == "month-2026-11"
    assert (month_cfg.output_dir / "last_run.json").exists()


def test_monthly_missing_day_is_caught(long_db):
    p = ReportPeriod.month(2026, 11)
    lines = load_sales(long_db, p)
    gap = lines[lines["order_date"] != date(2026, 11, 17)]
    with pytest.raises(DataSourceError, match="zero orders in the report month") as e:
        pipeline.check_data_quality(gap, p, 1)
    assert "2026-11-17" in e.value.detail
    pipeline.check_data_quality(lines, p, 1)  # the full month passes


def test_monthly_stale_month_alerts(month_cfg, monkeypatch):
    _offline_fx(monkeypatch)
    r = pipeline.run(month_cfg, ReportPeriod.month(2026, 12))  # data stops Dec 1
    assert not r.ok
    assert "stale" in r.error
    eml = (month_cfg.output_dir / "month-2026-12" / "alert_email.eml").read_text(errors="ignore")
    assert "Monthly report NOT sent" in eml


def _recording_run(seen):
    def fake_run(cfg, period, run_id=None):
        seen["p"] = period
        return pipeline.RunResult(ok=True, run_id="x", period=period.label)
    return fake_run


def test_cli_month_flag(month_cfg, monkeypatch):
    seen = {}
    monkeypatch.setattr(pipeline, "Config", lambda: month_cfg)
    monkeypatch.setattr(pipeline, "run", _recording_run(seen))
    assert pipeline.main(["--month", "2026-10"]) == 0
    assert seen["p"] == ReportPeriod.month(2026, 10)
    seen.clear()
    assert pipeline.main(["--period", "month"]) == 0
    assert seen["p"].kind == "month"


def test_lambda_event_month(monkeypatch, tmp_path):
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "mpl"))
    import lambda_function

    seen = {}
    monkeypatch.setattr(pipeline, "run", _recording_run(seen))
    lambda_function.handler({"month": "2026-11"}, None)
    assert seen["p"] == ReportPeriod.month(2026, 11)
    lambda_function.handler({"period": "month"}, None)
    assert seen["p"].kind == "month"
    lambda_function.handler({}, None)
    assert seen["p"].kind == "week"
