"""Threshold alerts, Slack delivery, the heartbeat ping and the missed-run delivery guard."""
import json
import re
from dataclasses import replace
from pathlib import Path

import pytest
import requests

import delivery_guard
from report import main as pipeline
from report.config import Config
from report.data_sources import ReportPeriod, convert_to_base, load_sales
from report.metrics import compute_metrics
from report.notify import heartbeat, post_to_slack, slack_alert_payload, slack_report_payload
from report.summary import Summary
from report.thresholds import check_thresholds

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def metrics(sample_db, fixed_fx, period):
    return compute_metrics(convert_to_base(load_sales(sample_db, period), fixed_fx, "USD"), fixed_fx, period,
                           "Test Store", "USD")


def _with(m, **kpis):
    """Copy of the metrics with some KPIs replaced by (current, previous)."""
    new = dict(m.kpis)
    for key, (cur, prev) in kpis.items():
        new[key] = replace(m.kpis[key], current=cur, previous=prev)
    return replace(m, kpis=new)


# ---------------------------------------------------------------------------
# Thresholds
# ---------------------------------------------------------------------------
def test_revenue_drop_crosses_threshold(metrics):
    m = _with(metrics, revenue=(75_000, 100_000))
    flags = check_thresholds(m, revenue_drop_pct=20)
    assert flags == ["Revenue fell 25.0% vs. last week ($75,000 vs $100,000); the alert threshold is a 20% drop."]


def test_small_drop_and_rises_are_quiet(metrics):
    assert check_thresholds(_with(metrics, revenue=(85_000, 100_000)), revenue_drop_pct=20) == []
    assert check_thresholds(_with(metrics, revenue=(150_000, 100_000)), revenue_drop_pct=20) == []
    assert check_thresholds(_with(metrics, revenue=(10, 0)), revenue_drop_pct=20) == []  # no baseline


def test_rules_can_be_switched_off(metrics):
    m = _with(metrics, revenue=(10_000, 100_000), orders=(10, 100), refund_rate=(30.0, 2.0))
    assert check_thresholds(m) == []
    assert len(check_thresholds(m, 20, 25, 8)) == 3


def test_refund_rate_and_monthly_wording(metrics):
    m = _with(metrics, refund_rate=(9.5, 3.0))
    m = replace(m, period=ReportPeriod.month(2026, 11))
    assert check_thresholds(m, refund_rate_max=8) == [
        "Refund rate was 9.5% this month, above the 8% limit (3.0% last month)."]


def test_threshold_env_off(monkeypatch):
    monkeypatch.setenv("ALERT_REVENUE_DROP_PCT", "off")
    monkeypatch.setenv("ALERT_ORDERS_DROP_PCT", "")
    monkeypatch.setenv("ALERT_REFUND_RATE_MAX", "5.5")
    c = Config()
    assert (c.alert_revenue_drop_pct, c.alert_orders_drop_pct, c.alert_refund_rate_max) == (None, None, 5.5)


def test_flags_reach_email_pdf_and_slack(sample_db, tmp_path, period, fixed_fx, monkeypatch):
    monkeypatch.setattr(pipeline, "fetch_fx_rates", lambda *a, **k: fixed_fx)
    cfg = replace(Config(), db_path=sample_db, output_dir=tmp_path / "out", email_enabled=False,
                  ai_summary_enabled=False, alert_revenue_drop_pct=-1000)  # any change at all trips it
    r = pipeline.run(cfg, period)
    assert r.ok and len(r.flags) == 1
    out = cfg.output_dir / period.slug
    eml = (out / "report_email.eml").read_text(errors="ignore")
    assert "Subject: [Heads up] Weekly report" in eml
    assert "HEADS UP" in eml
    slack = json.loads((out / "slack_message.json").read_text(encoding="utf-8"))
    assert slack["text"].startswith("Heads up:")
    assert ":warning: *Heads up*" in json.dumps(slack)


# ---------------------------------------------------------------------------
# Slack
# ---------------------------------------------------------------------------
class _Resp:
    def __init__(self, status):
        self.status_code = status


class _Http:
    def __init__(self, result):
        self.result, self.calls = result, []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        if isinstance(self.result, Exception):
            raise self.result
        return _Resp(self.result)


def test_slack_payload_escapes_and_summarises(metrics):
    s = Summary("Revenue <up> & away", ["a < b", "c"], source="fallback")
    p = slack_report_payload(metrics, s, ["Revenue fell 25%"], ["r.pdf", "r.xlsx"])
    text = json.dumps(p)
    assert "Revenue &lt;up&gt; &amp; away" in text and "a &lt; b" in text
    assert p["blocks"][0]["type"] == "header" and "Weekly report" in p["blocks"][0]["text"]["text"]
    assert "r.pdf, r.xlsx" in text
    assert len(p["blocks"][2 + 1]["fields"]) == 4   # header, heads-up, summary, KPI fields


def test_slack_alert_payload():
    p = slack_alert_payload("Shop", "Nov 2026", "Monthly", "Google Sheet", "missing required columns", "sku", "run1")
    assert "Monthly report NOT sent" in p["text"]
    assert "`sku`" in p["blocks"][0]["text"]["text"]


@pytest.mark.parametrize("result,expected", [
    (200, "posted to Slack"),
    (404, "Slack FAILED (HTTP 404)"),
    (requests.ConnectionError(), "Slack FAILED (ConnectionError)"),
])
def test_post_to_slack_never_raises(result, expected):
    http = _Http(result)
    assert post_to_slack("https://hooks.slack.test/x", {"text": "hi"}, session=http) == expected
    assert http.calls[0][1]["json"] == {"text": "hi"}


def test_no_webhook_means_no_post():
    http = _Http(200)
    assert post_to_slack("", {"text": "hi"}, session=http) == "" and http.calls == []


def test_slack_follows_the_email_switch(sample_db, tmp_path, period, fixed_fx, monkeypatch):
    monkeypatch.setattr(pipeline, "fetch_fx_rates", lambda *a, **k: fixed_fx)
    posts = []
    monkeypatch.setattr(pipeline, "post_to_slack", lambda url, payload: posts.append((url, payload)) or "posted")
    monkeypatch.setattr(pipeline, "deliver", lambda *a, **k: "sent via SES (m-1)")
    cfg = replace(Config(), db_path=sample_db, output_dir=tmp_path / "out", ai_summary_enabled=False,
                  slack_webhook_url="https://hooks.slack.test/x")
    pipeline.run(replace(cfg, email_enabled=False), period)
    assert posts == []                                  # dry runs never post
    r = pipeline.run(replace(cfg, email_enabled=True), period)
    assert r.slack == "posted" and len(posts) == 1
    r = pipeline.run(replace(cfg, email_enabled=True, db_path=tmp_path / "missing.db"), period)
    assert not r.ok and "NOT sent" in posts[-1][1]["text"]  # the alert goes to Slack too


# ---------------------------------------------------------------------------
# Heartbeat
# ---------------------------------------------------------------------------
def test_heartbeat_success_and_fail_urls():
    http = _Http(200)
    assert heartbeat("https://hc.test/ping/abc/", ok=True, message="fine", session=http) == "heartbeat sent"
    assert heartbeat("https://hc.test/ping/abc", ok=False, message="broke", session=http) == "heartbeat sent (fail)"
    assert [c[0] for c in http.calls] == ["https://hc.test/ping/abc", "https://hc.test/ping/abc/fail"]
    assert heartbeat("https://hc.test/x", ok=True, session=_Http(requests.Timeout())) == "heartbeat FAILED (Timeout)"
    assert heartbeat("", ok=True) == ""


def test_pipeline_pings_on_success_alert_and_crash(sample_db, tmp_path, period, fixed_fx, monkeypatch):
    monkeypatch.setattr(pipeline, "fetch_fx_rates", lambda *a, **k: fixed_fx)
    pings = []
    monkeypatch.setattr(pipeline, "heartbeat", lambda url, ok, message="": pings.append(ok) or "sent")
    cfg = replace(Config(), db_path=sample_db, output_dir=tmp_path / "out", email_enabled=False,
                  ai_summary_enabled=False, heartbeat_url="https://hc.test/ping/abc")
    assert pipeline.run(cfg, period).heartbeat == "sent"
    pipeline.run(replace(cfg, db_path=tmp_path / "missing.db"), period)
    monkeypatch.setattr(pipeline, "build_pdf", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        pipeline.run(cfg, period)
    assert pings == [True, False, False]


# ---------------------------------------------------------------------------
# Delivery guard (missed-run backup)
# ---------------------------------------------------------------------------
class _GetHttp:
    def __init__(self, payload=None, exc=None):
        self.payload, self.exc, self.calls = payload, exc, []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        if self.exc:
            raise self.exc
        resp = requests.Response()
        resp.status_code = 200
        resp._content = json.dumps(self.payload).encode()
        return resp


def test_marker_name():
    assert delivery_guard.marker_name(ReportPeriod.month(2026, 11)) == "delivered-month-2026-11"


@pytest.mark.parametrize("artifacts,expected", [
    ([{"name": "delivered-week-ending-2026-12-13", "expired": False}], True),
    ([{"name": "delivered-week-ending-2026-12-13", "expired": True}], False),
    ([], False),
])
def test_already_delivered(artifacts, expected):
    http = _GetHttp({"total_count": len(artifacts), "artifacts": artifacts})
    assert delivery_guard.already_delivered("delivered-week-ending-2026-12-13", "o/r", "tok", session=http) is expected
    url, kw = http.calls[0]
    assert url == "https://api.github.com/repos/o/r/actions/artifacts"
    assert kw["params"]["name"] == "delivered-week-ending-2026-12-13"
    assert kw["headers"]["Authorization"] == "Bearer tok"


def test_guard_fails_open():
    assert delivery_guard.already_delivered("x", "o/r", "tok", session=_GetHttp(exc=requests.ConnectionError())) is False
    assert delivery_guard.already_delivered("x", "", "", session=_GetHttp({})) is False


def test_guard_writes_github_outputs(tmp_path, monkeypatch):
    out = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert delivery_guard.main(["--period", "month", "--month", "2026-11"]) == 0
    assert out.read_text().splitlines() == ["period=month", "slug=month-2026-11", "label=November 2026",
                                            "already_delivered=false"]


def test_workflow_schedules_map_to_the_right_period():
    """The workflow tells weekly from monthly crons by the ' 1 * *' ending; keep the crons in line with that."""
    wf = (ROOT / ".github" / "workflows" / "weekly-report.yml").read_text(encoding="utf-8")
    crons = re.findall(r'- cron: "([^"]+)"\s*#\s*(\w+)', wf)
    assert len(crons) == 4
    for cron, kind in crons:
        assert cron.endswith(" 1 * *") == (kind == "monthly"), cron
        assert not cron.startswith("0 "), "avoid top-of-the-hour slots"
    assert "already_delivered != 'true'" in wf and "delivered-${{" not in wf


def test_tests_never_reach_live_services(monkeypatch):
    """Regression: the workflow's HEARTBEAT_URL leaked into the test step and pinged the real monitor."""
    c = Config()
    assert (c.heartbeat_url, c.slack_webhook_url, c.email_enabled) == ("", "", False)
