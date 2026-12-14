"""Decide which period a scheduled run reports on, and whether it was already delivered.

GitHub's scheduled runs are best-effort: a slot can start late or not at all. The workflow
therefore has a primary schedule *and* a backup a few hours later. Both call this script:

  * it works out the period (last full week or month, or the one given),
  * with ``--check`` it asks the GitHub API whether an artifact named ``delivered-<period>``
    exists (the workflow uploads one after every successful send),
  * and it writes ``period``, ``slug`` and ``already_delivered`` to ``$GITHUB_OUTPUT``.

So the backup run sends the report only when the primary one didn't, and a re-run of the
schedule never emails the same report twice. If the API can't be reached, the guard says
"not delivered": a rare duplicate email is better than a missed report.

    python scripts/delivery_guard.py --period week --check
    python scripts/delivery_guard.py --period month --month 2026-11
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import date
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from report.data_sources import ReportPeriod  # noqa: E402

log = logging.getLogger("delivery_guard")

MARKER_PREFIX = "delivered-"


def marker_name(period: ReportPeriod) -> str:
    return MARKER_PREFIX + period.slug


def already_delivered(name: str, repo: str, token: str, api_url: str = "https://api.github.com",
                      session=None, timeout: float = 15.0) -> bool:
    """True if a non-expired artifact called ``name`` exists in ``repo``. Fails open (False) on API errors."""
    if not (repo and token):
        log.warning("GITHUB_REPOSITORY or token missing: can't check for an earlier delivery")
        return False
    http = session or requests
    try:
        resp = http.get(f"{api_url.rstrip('/')}/repos/{repo}/actions/artifacts",
                        params={"name": name, "per_page": 20},
                        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                 "X-GitHub-Api-Version": "2022-11-28"},
                        timeout=timeout)
        resp.raise_for_status()
        artifacts = resp.json().get("artifacts", [])
    except (requests.RequestException, ValueError) as exc:
        log.warning("Could not check for an earlier delivery (%s); running anyway", type(exc).__name__)
        return False
    return any(a.get("name") == name and not a.get("expired") for a in artifacts)


def resolve_period(kind: str, week_ending: str = "", month: str = "", today: date | None = None) -> ReportPeriod:
    if week_ending:
        return ReportPeriod.ending(date.fromisoformat(week_ending))
    if month:
        return ReportPeriod.parse_month(month)
    return ReportPeriod.latest(kind, today)


def write_outputs(values: dict[str, str]) -> None:
    lines = [f"{k}={v}" for k, v in values.items()]
    out = os.getenv("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    print("\n".join(lines))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--period", choices=["week", "month"], default="week")
    ap.add_argument("--week-ending", default="")
    ap.add_argument("--month", default="")
    ap.add_argument("--check", action="store_true", help="ask the GitHub API whether it was already delivered")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    period = resolve_period(args.period, args.week_ending, args.month)
    done = False
    if args.check:
        done = already_delivered(marker_name(period), os.getenv("GITHUB_REPOSITORY", ""),
                                 os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN", ""),
                                 os.getenv("GITHUB_API_URL", "https://api.github.com"))
        log.info("%s report for %s: %s", period.cadence, period.label,
                 "already delivered, nothing to do" if done else "not delivered yet")
    write_outputs({"period": period.kind, "slug": period.slug, "label": period.label,
                   "already_delivered": str(done).lower()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
