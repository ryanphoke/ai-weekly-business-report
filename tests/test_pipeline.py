"""End-to-end runs: a good run produces files; every data failure produces an alert and no report."""
import shutil
from email import policy
from email.parser import BytesParser
import sqlite3
from dataclasses import replace

import pandas as pd
import pytest
import requests

from report import main as pipeline
from report.config import Config
from report.data_sources import DataSourceError, ReportPeriod, fetch_fx_rates


@pytest.fixture
def cfg(sample_db, tmp_path):
    return replace(Config(), db_path=sample_db, output_dir=tmp_path / "out", email_enabled=False,
                   ai_summary_enabled=False, email_to=["team@example.com"], alert_to=["ops@example.com"])


@pytest.fixture
def offline_fx(monkeypatch, fixed_fx):
    monkeypatch.setattr(pipeline, "fetch_fx_rates", lambda *a, **k: fixed_fx)


def _out_files(cfg, period):
    d = cfg.output_dir / f"week-ending-{period.end}"
    return {p.name for p in d.iterdir()} if d.exists() else set()


def test_successful_run_builds_pdf_excel_and_email(cfg, period, offline_fx):
    r = pipeline.run(cfg, period)
    assert r.ok, r.error
    files = _out_files(cfg, period)
    assert f"weekly_report_{period.end}.pdf" in files
    assert f"weekly_report_{period.end}.xlsx" in files
    assert {"report_email.eml", "report_email_preview.html", "daily_revenue.png"} <= files
    assert "alert_email.eml" not in files
    raw = (cfg.output_dir / f"week-ending-{period.end}" / "report_email.eml").read_bytes()
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    assert msg["Subject"].startswith("Weekly report")
    names = {p.get_filename() for p in msg.iter_attachments()}
    assert names == {f"weekly_report_{period.end}.pdf", f"weekly_report_{period.end}.xlsx"}
    assert any(p.get_content_type() == "image/png" for p in msg.walk())  # inline chart


def _assert_alerted(r, cfg, period, source):
    assert not r.ok
    files = _out_files(cfg, period)
    assert "alert_email.eml" in files
    assert not any(f.endswith(".pdf") or f.endswith(".xlsx") for f in files), "no report on failure"
    eml = (cfg.output_dir / f"week-ending-{period.end}" / "alert_email.eml").read_text(errors="ignore")
    assert source in eml


def test_missing_database_sends_alert(cfg, period, offline_fx):
    r = pipeline.run(replace(cfg, db_path=cfg.db_path.with_name("nope.db")), period)
    _assert_alerted(r, cfg, period, "sales database")


def test_stale_data_sends_alert(cfg, offline_fx):
    future = ReportPeriod.ending(pd.Timestamp("2026-11-22").date())  # DB ends 2026-11-16
    r = pipeline.run(cfg, future)
    _assert_alerted(r, cfg, future, "sales database")


def test_partial_day_gap_sends_alert(cfg, period, offline_fx, tmp_path):
    db = tmp_path / "gappy.db"
    shutil.copy(cfg.db_path, db)
    con = sqlite3.connect(db)
    con.execute("DELETE FROM order_items WHERE order_id IN (SELECT order_id FROM orders WHERE date(ordered_at) = ?)",
                (str(period.start),))
    con.execute("DELETE FROM orders WHERE date(ordered_at) = ?", (str(period.start),))
    con.commit()
    con.close()
    r = pipeline.run(replace(cfg, db_path=db), period)
    _assert_alerted(r, cfg, period, "zero orders")


def test_fx_api_down_sends_alert(cfg, period, monkeypatch):
    def boom(*a, **k):
        raise DataSourceError("exchange-rate API", "timed out after 15s", "https://api.example")
    monkeypatch.setattr(pipeline, "fetch_fx_rates", boom)
    r = pipeline.run(cfg, period)
    _assert_alerted(r, cfg, period, "exchange-rate API")


class _Resp:
    def __init__(self, status, payload):
        self.status_code, self._payload = status, payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def json(self):
        return self._payload


class _Session:
    def __init__(self, resp):
        self.resp = resp

    def get(self, *a, **k):
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp


def test_fx_fetch_forward_fills_weekends(period):
    payload = {"rates": {"2026-10-30": {"EUR": 0.9}, "2026-11-06": {"EUR": 0.92}, "2026-11-13": {"EUR": 0.95}}}
    fx = fetch_fx_rates("https://x", "USD", ["EUR", "USD"], period, session=_Session(_Resp(200, payload)))
    assert len(fx) == 14 and not fx.isna().any().any()
    assert fx.loc[period.end, "EUR"] == 0.95          # Sunday uses Friday's rate


@pytest.mark.parametrize("resp,reason", [
    (_Resp(503, {}), "HTTP 503"),
    (_Resp(200, {"rates": {}}), "no rates"),
    (_Resp(200, {"rates": {"2026-11-02": {"GBP": 0.8}}}), "missing"),
    (requests.Timeout(), "timed out"),
])
def test_fx_fetch_failures_raise_data_source_error(period, resp, reason):
    with pytest.raises(DataSourceError, match=reason):
        fetch_fx_rates("https://x", "USD", ["EUR"], period, session=_Session(resp))
