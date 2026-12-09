"""The AI summary is only accepted if every number in it comes from the fact sheet."""
from types import SimpleNamespace

import pytest

from report.data_sources import convert_to_base, load_sales
from report.metrics import compute_metrics, metrics_to_facts
from report.summary import generate_summary, ungrounded_numbers


@pytest.fixture
def metrics(sample_db, fixed_fx, period):
    lines = convert_to_base(load_sales(sample_db, period), fixed_fx, "USD")
    return compute_metrics(lines, fixed_fx, period, "Test Store", "USD")


class FakeClient:
    """Stands in for anthropic.Anthropic(); returns canned replies in order."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        text = self.replies.pop(0)
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)])


def _grounded_text(m) -> str:
    f = metrics_to_facts(m)
    rev = f["kpis"]["revenue"]
    top = f["top_products"][0]
    return (f"Revenue was {rev['this_week']} ({rev['change']} vs last week).\n"
            f"- Orders: {f['kpis']['orders']['this_week']}.\n"
            f"- {top['product']} led with {top['revenue']}.\n"
            f"- Refund rate was {f['kpis']['refund_rate']['this_week']}.")


def test_grounding_accepts_fact_sheet_numbers(metrics):
    facts = metrics_to_facts(metrics)
    assert ungrounded_numbers(_grounded_text(metrics), facts) == []


def test_grounding_allows_rounded_percentages(metrics):
    facts = metrics_to_facts(metrics)
    pct = facts["kpis"]["revenue"]["change"]  # e.g. "+8.3%"
    rounded = f"{round(float(pct.rstrip('%'))):+d}%"
    assert ungrounded_numbers(f"Revenue moved {rounded}.", facts) == []


def test_grounding_rejects_invented_numbers(metrics):
    facts = metrics_to_facts(metrics)
    assert ungrounded_numbers("Revenue was $123,456,789 and grew 987.6%.", facts) == ["$123,456,789", "987.6%"]


def test_grounding_parses_negative_money(metrics):
    facts = {"category_change": "-$7,152"}
    # sign may be dropped when the wording carries direction ("fell $7,152")
    assert ungrounded_numbers("Apparel fell $7,152.", facts) == []
    assert ungrounded_numbers("Apparel fell -$7,152.", facts) == []
    # and a negative amount that isn't in the facts is caught, not skipped
    assert ungrounded_numbers("Apparel fell -$9,999.", facts) == ["-$9,999"]


def test_ai_summary_used_when_grounded(metrics):
    client = FakeClient([_grounded_text(metrics)])
    s = generate_summary(metrics, "claude-opus-5-5", client=client)
    assert s.source == "ai"
    assert len(s.bullets) == 3
    call = client.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert "Weekly fact sheet" in call["messages"][0]["content"]


def test_ai_summary_retries_then_succeeds(metrics):
    client = FakeClient(["Revenue jumped 999.9% to $1,000,000,000.\n- a\n- b\n- c", _grounded_text(metrics)])
    s = generate_summary(metrics, "claude-opus-5-5", client=client)
    assert s.source == "ai"
    assert len(client.calls) == 2
    assert "999.9%" in client.calls[1]["messages"][-1]["content"]  # the retry names the bad numbers


def test_ai_summary_falls_back_after_two_failures(metrics):
    bad = "Revenue jumped 999.9% to $1,000,000,000.\n- a\n- b\n- c"
    s = generate_summary(metrics, "claude-opus-5-5", client=FakeClient([bad, bad]))
    assert s.source == "fallback"
    assert "grounding" in s.note
    assert ungrounded_numbers(s.text, metrics_to_facts(metrics)) == []  # the fallback is grounded too


def test_fallback_when_disabled(metrics):
    s = generate_summary(metrics, "claude-opus-5-5", enabled=False)
    assert s.source == "fallback"
    assert s.headline.startswith("Revenue was $")
