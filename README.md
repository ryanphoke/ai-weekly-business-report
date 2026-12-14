# Automated Weekly (or Monthly) Business Report with AI Summary

[![Tests](https://github.com/ryanphoke/ai-weekly-business-report/actions/workflows/tests.yml/badge.svg)](https://github.com/ryanphoke/ai-weekly-business-report/actions/workflows/tests.yml)

Most teams have someone who spends Monday morning pulling last week's numbers into a spreadsheet,
pasting charts into a document and writing "Revenue was up 8%, mostly because of...". This project
does that job automatically.

Every Monday at 7:00 (and, if you want it, on the 1st of every month) it:

1. pulls last week's (or last month's) orders from the store's data (a SQL database, a CSV export or a
   **Google Sheet**), plus daily exchange rates from a public API,
2. computes the key numbers (revenue, orders, average order value, top products, categories, markets) and the change vs. the period before,
3. draws the charts,
4. asks Claude to write a short executive summary from those numbers only, then checks every figure it wrote,
5. builds a **PDF** and an **Excel** report, **emails** them through Amazon SES and, optionally, posts the
   summary to **Slack**,
6. flags business thresholds you set (for example "revenue down 20%") in a **heads-up** box at the top.

If a data source is down or its data looks incomplete, nobody gets a misleading report: the run sends an
**alert email** (and Slack message) that names the source that failed instead. If the job doesn't run at
all, a missed-run backup and an optional cron-monitor check-in catch it.

| The Monday email | When a threshold is crossed | When a data source fails |
|---|---|---|
| ![Report email](samples/email_report_screenshot.png) | ![Report email with a heads-up box: revenue fell 15.5%, orders fell 12.4%](samples/email_heads_up_screenshot.png) | ![Alert email, as received in Gmail via Amazon SES](samples/email_alert_gmail.png) |

Sample output in this repo: [`samples/sample_report.pdf`](samples/sample_report.pdf) ·
[`samples/sample_report.xlsx`](samples/sample_report.xlsx) · a monthly report,
[`samples/sample_monthly_report.pdf`](samples/sample_monthly_report.pdf) · the Slack message,
[`samples/sample_slack_message.json`](samples/sample_slack_message.json) · the raw emails as `.eml` files.
The heads-up example uses thresholds of 15% (revenue) and 10% (orders); the defaults are 20% and 25%.

The same run, posted to Slack (from a real run of the GitHub Actions workflow):

![Slack message with the summary and KPIs](samples/slack_message_screenshot.png)

---

## How it works

```mermaid
flowchart LR
    S[EventBridge Scheduler<br/>or GitHub Actions cron<br/>Mon 07:00 / 1st of month] --> L[Python job]
    DB[(Sales data<br/>SQLite, CSV or<br/>Google Sheet)] --> L
    FX[Frankfurter API<br/>ECB exchange rates] --> L
    L --> Q{Data checks pass?}
    Q -- no --> A[Alert email via SES]
    Q -- yes --> M[Metrics<br/>pandas] --> C[Charts<br/>matplotlib]
    M --> AI[Summary<br/>Claude API] --> G{Every number<br/>in the fact sheet?}
    G -- no, after 1 retry --> F[Automated summary]
    G -- yes --> R
    F --> R[PDF + Excel<br/>ReportLab, openpyxl]
    C --> R --> E[Report email via SES<br/>+ Slack, heads-up flags]
    L -.-> H[Heartbeat ping<br/>to a cron monitor]
```

### The scenario

*Northwind Outdoor Co.* is a fictional online outdoor-gear store. It sells about 25 products in 6
categories to customers in the US, Canada, the UK, Germany and France, and **each customer pays in
their own currency**. Reporting in USD therefore needs that day's exchange rate for every order, which
is why the report depends on a public API as well as the database.

`scripts/generate_sample_data.py` creates a year of realistic fake history: growth over the year,
busier weekends, a summer season, a Black Friday spike, December gift buying, repeat and new
customers, promo discounts and a few refunds.

### What's in the report

- **Summary** written by Claude, at the top: one headline sentence and three bullets.
- **Heads-up box** (only when a threshold is crossed): e.g. "Revenue fell 20.9% vs. last week ($62,506 vs
  $79,037); the alert threshold is a 20% drop."
- **KPI tiles**: revenue, orders, average order value, units, customers, new customers, refund rate and
  best day, each with ▲/▼ change vs. the previous period and its value.
- **Charts**: daily revenue vs. the same day last week (or day 1-31 vs. last month), top 5 products, and
  revenue change by category.
- **Tables**: top products, categories and markets, each with the previous period and % change.
- **Method note**: how revenue is defined, and the exchange rates used.
- **Excel**: the same tables as separate sheets, a live-formula KPI table, the charts, and every order line
  of the period (local price, rate-converted USD total) so anyone can check a number.

**Weekly or monthly.** `REPORT_PERIOD=month` (or `--period month`) reports on the last full calendar month
against the month before. Every label follows: "Monthly Business Report · November 2026 · compared with
October 2026", "vs last mo", `monthly_report_2026-11.pdf`, and the AI summary is told it is a monthly
report. Both can run side by side.

### How the summary stays tied to the numbers

LLM summaries of business data go wrong in a predictable way: they invent a plausible percentage.
This project guards against that in three steps ([`report/summary.py`](report/summary.py)):

1. **Claude only sees the computed fact sheet**, a small JSON of already-formatted figures, never raw rows.
   It is told to copy figures exactly and not to calculate new ones.
2. **Every number in its reply is checked** against the fact sheet. Rounding is allowed: `+8.3%` may be
   written as `+8%`.
3. **If a number can't be traced**, Claude gets one retry that names the bad figures. If the retry also
   fails, or the API is down or not configured, the report uses a template summary built directly from
   the metrics, and the report labels it as such.

So the report always goes out, and its summary never contains a number that isn't in the data.

### Failure handling

| What goes wrong | What happens |
|---|---|
| Database file missing, query fails, schema changed | Alert email, no report |
| CSV or Google Sheet: missing column, unreadable date or number, unknown status, sheet not shared | Alert email naming the column or the sheet rows to fix |
| No orders in the period, or the comparison period is empty | Alert email ("nightly sync may not have run") |
| Data is stale: the newest order is before the end of the period | Alert email |
| A day in the period has zero orders (partial load) | Alert email listing the missing days |
| Exchange-rate API down, timing out, HTTP error, missing currency | Alert email, no report (revenue would be wrong) |
| Claude API unavailable or the summary fails the number check | Report still sent, with the automated summary, labelled |
| The alert email itself can't be sent | The Lambda invocation fails; a CloudWatch alarm on Lambda errors fires |
| A business threshold is crossed (revenue or orders drop, refund rate) | Report still sent, with a heads-up box, a `[Heads up]` subject and a Slack message |
| Slack or the cron monitor is down | Logged; the email still goes out |
| The scheduled run never starts (GitHub drops it) | A backup run later that day sends the report; it skips itself if the first run already delivered |
| The job doesn't run at all | With `HEARTBEAT_URL` set, the cron monitor alerts when the check-in doesn't arrive |

Try the alert path locally:

```bash
python -m report.main --simulate-failure fx      # exchange-rate API unreachable
python -m report.main --simulate-failure db      # database missing
python -m report.main --simulate-failure stale   # a period the data doesn't cover yet
```

---

## Run it locally

Requires Python 3.11+.

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python scripts/generate_sample_data.py      # creates data/store.db (data through yesterday)
python -m report.main                       # last full Mon-Sun week; nothing is emailed
```

Output lands in `output/week-ending-YYYY-MM-DD/` (or `output/month-YYYY-MM/`): the PDF, the Excel file,
the chart PNGs, the exact email as `report_email.eml`, `report_email_preview.html`, which you can open in a
browser, and `slack_message.json`, the Slack message that would be posted.

**AI summary.** Copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY` (from the
[Claude Console](https://platform.claude.com/)). Without a key, everything still works and the
report uses the automated summary. The default model is `claude-opus-5-5`; change it with `ANTHROPIC_MODEL`.

**Options**

```bash
python -m report.main --week-ending 2026-11-29   # a specific week (must be a Sunday)
python -m report.main --period month             # last full calendar month
python -m report.main --month 2026-11            # a specific month
python -m report.main --no-ai                    # skip Claude
python -m report.main --send                     # actually email through SES (and post to Slack)
```

**Other data sources.** The default is the SQLite database. For a store that lives in a spreadsheet:

```bash
SALES_SOURCE=csv SALES_CSV_PATH=exports/orders.csv python -m report.main
SALES_SOURCE=sheets SALES_SHEET_ID=1AbC... GOOGLE_SERVICE_ACCOUNT_FILE=sa.json python -m report.main
```

One row per order line. Required columns: `order_id, ordered_at, currency, status, customer_id, sku,
quantity, unit_price`. Optional: `country, product, category, customer_created_at` (without a signup date,
a customer's first order in the data counts as their start). Headers like "Unit Price" are fine, as are
prices like "$1,200.50" and dates in common formats. Status is one of completed, refunded, cancelled or
pending. For Google Sheets, create a service account, share the sheet with its email as **Viewer**, and
point `GOOGLE_SERVICE_ACCOUNT_FILE` at its JSON key; the report asks for read-only access. A bad cell
stops the run with an alert that names the sheet rows to fix, rather than a report built on bad data.

**Tests** (offline; no API keys or network needed):

```bash
pip install pytest
pytest -q
```

74 tests cover the metric math and currency conversion, the number-grounding check, Claude's retry and
fallback (using a fake client), weekly and monthly runs (month lengths, year rollover, leap years), the CSV
and Google Sheets loaders (they must give exactly the same numbers as the database), threshold alerts, Slack,
the heartbeat, the missed-run guard, and every alert path.

**Regenerate the showcase files** in `samples/` (Chrome or Edge is needed for the screenshots):

```bash
python scripts/build_samples.py
```

---

## Deploy

Choose one scheduler. Both use the same code.

### Option A: GitHub Actions (simplest)

[`.github/workflows/weekly-report.yml`](.github/workflows/weekly-report.yml) runs on a Monday cron
(`17 12 * * 1`, which is 07:17 in New York in winter) and a monthly one on the 1st. It runs the tests, builds
the report, emails it, and keeps the PDF, Excel and charts as a build artifact for 30 days. You can also run
it by hand from the **Actions** tab, with a week or month, a send toggle and a failure simulation.

**Missed-run backup.** GitHub runs scheduled workflows on a best-effort basis: runs can start late, and
under load a slot can be dropped. (That happened to this repo's run on Monday, December 14, 2026.) So
every report has a second, backup slot about three and a half hours later. Both slots start with
[`scripts/delivery_guard.py`](scripts/delivery_guard.py), which asks the GitHub API whether a
`delivered-<period>` artifact exists. The workflow uploads one after every successful send. The backup
therefore sends only when the first slot didn't, and re-running a schedule never emails the same report
twice. If the API can't be reached, the guard runs the report anyway: a rare duplicate beats a missed report.

**Check-in.** Set the `HEARTBEAT_URL` secret to a cron-monitor check URL (healthchecks.io or any
monitor that uses the same URL style). The job pings it on success and pings `<url>/fail` on failure. If no
ping arrives within the window you set, the monitor alerts. That covers the one case the job can't report itself:
it never ran.

For a client who needs the email every Monday without fail, Option B is still the stronger choice:
EventBridge Scheduler is a managed AWS service, and the CloudWatch alarm reports any failed run.

Repository settings:

| Kind | Name | Value |
|---|---|---|
| Secret | `ANTHROPIC_API_KEY` | Claude API key |
| Secret | `AWS_ROLE_ARN` | IAM role the workflow assumes through GitHub OIDC (needs `ses:SendRawEmail`) |
| Variable | `REPORT_FROM_EMAIL` | SES-verified sender |
| Variable | `REPORT_TO_EMAILS` | comma-separated recipients |
| Variable | `ALERT_TO_EMAILS` | optional; defaults to the recipients |
| Variable | `AWS_REGION` | e.g. `us-east-1` |
| Secret | `SLACK_WEBHOOK_URL` | optional Slack incoming webhook |
| Secret | `HEARTBEAT_URL` | optional cron-monitor check-in URL |

When you write the role's trust policy, match the `sub` claim GitHub actually sends. Repos may get
the ID-based form `repo:OWNER@OWNER_ID/REPO@REPO_ID:ref:refs/heads/main` rather than
`repo:OWNER/REPO:ref:refs/heads/main`. If the workflow fails with *Not authorized to perform
sts:AssumeRoleWithWebIdentity*, look up the failed `AssumeRoleWithWebIdentity` event in CloudTrail;
its `userName` is the exact value to put in the trust policy.

### Option B: AWS Lambda + EventBridge Scheduler (SAM)

[`infra/template.yaml`](infra/template.yaml) deploys:

- the function as a **container image** (pandas and matplotlib come close to Lambda's 250 MB limit for zip packages),
- an **EventBridge Scheduler** cron, `cron(0 7 ? * MON *)` in `America/New_York`, so daylight saving time is handled,
  plus a monthly one on the 1st when `MonthlyReport=true`,
- optional `SlackWebhookUrl` and `HeartbeatUrl` parameters (both `NoEcho`),
- IAM permissions for SES and for one SSM parameter,
- a **CloudWatch alarm** on function errors.

```bash
# 1. Store the Claude key encrypted, not as a plain environment variable
aws ssm put-parameter --name /weekly-report/anthropic-api-key --type SecureString --value "sk-ant-..."

# 2. Build and deploy
sam build -t infra/template.yaml
sam deploy --guided      # asks for ReportFromEmail, ReportToEmails, ...

# 3. Test it without waiting for Monday
aws lambda invoke --function-name <FunctionName> --payload '{}' out.json
aws lambda invoke --function-name <FunctionName> \
    --cli-binary-format raw-in-base64-out --payload '{"week_ending":"2026-11-29"}' out.json
aws lambda invoke --function-name <FunctionName> \
    --cli-binary-format raw-in-base64-out --payload '{"month":"2026-11"}' out.json
```

`DemoMode=true` (the default) regenerates the fake database inside the function on every run, so
"last week" always has data. For a real store, set it to `false` and point `SALES_DB_PATH` (or
`SALES_SOURCE`, or the `load_sales()` query) at the real source.

### Amazon SES setup

New SES accounts start in the **sandbox**: you can send only **to and from verified addresses**, which
is fine for a demo.

1. In the SES console, open **Verified identities** and verify the sender address, plus each recipient while you're in the sandbox.
2. Use the same region as `AWS_REGION`.
3. To email arbitrary recipients, request production access in the SES console.

The email is sent as a raw MIME message: an HTML body with the chart embedded inline, a plain-text
fallback, and the PDF and Excel files attached.

---

## Re-running a week or month

After an alert, fix the source, then re-run the same period:

```bash
python -m report.main --week-ending 2026-11-29 --send
python -m report.main --month 2026-11 --send
# GitHub Actions: "Run workflow" with week_ending or month set
# Lambda: invoke with {"week_ending": "2026-11-29"} or {"month": "2026-11"}
```

---

## Configuration

All settings are environment variables. See [`.env.example`](.env.example).

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | | Claude API key. Without it, the automated summary is used |
| `ANTHROPIC_MODEL` | `claude-opus-5-5` | Model that writes the summary |
| `AI_SUMMARY_ENABLED` | `true` | Turn the AI summary off |
| `REPORT_PERIOD` | `week` | `week` (Mon-Sun) or `month` (calendar month) |
| `SALES_SOURCE` | `sqlite` | `sqlite`, `csv` or `sheets` |
| `SALES_DB_PATH` | `data/store.db` | Sales database |
| `SALES_CSV_PATH` | `data/orders.csv` | CSV export, when `SALES_SOURCE=csv` |
| `SALES_SHEET_ID` / `SALES_SHEET_TAB` | / `Orders` | Google Sheet and tab, when `SALES_SOURCE=sheets` |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | | Service-account JSON key for the sheet |
| `REPORT_CURRENCY` | `USD` | Currency the report is in |
| `FX_API_URL` | `https://api.frankfurter.dev/v1` | Exchange-rate API |
| `EMAIL_ENABLED` | `false` | Send through SES. When false, the `.eml` and preview are only saved |
| `REPORT_FROM_EMAIL` / `REPORT_TO_EMAILS` / `ALERT_TO_EMAILS` | | Addresses (comma-separated lists) |
| `AWS_REGION` | `us-east-1` | SES region |
| `MAKE_PDF` / `MAKE_EXCEL` | `true` | Which attachments to build |
| `MIN_ORDERS_PER_WEEK` | `1` | Below this many orders in the period, alert instead of reporting |
| `ALERT_REVENUE_DROP_PCT` | `20` | Heads-up when revenue falls more than this % vs. the previous period (`off` to disable) |
| `ALERT_ORDERS_DROP_PCT` | `25` | Same for orders |
| `ALERT_REFUND_RATE_MAX` | `8` | Heads-up when the refund rate is above this % |
| `SLACK_WEBHOOK_URL` | | Slack incoming webhook; posts when email is sent |
| `HEARTBEAT_URL` | | Cron-monitor check-in: pinged on success, `<url>/fail` on failure |

## Project layout

```
report/
  config.py          settings from environment variables
  data_sources.py    report periods (week / month), sales DB, CSV and Google Sheets loaders,
                     exchange-rate client, currency conversion, DataSourceError
  metrics.py         KPIs, daily, products, categories, markets, and the fact sheet for the AI
  charts.py          matplotlib charts
  summary.py         Claude summary, number-grounding check, retry, template fallback
  pdf_report.py      ReportLab PDF
  excel_report.py    openpyxl workbook
  emailer.py         report and alert emails, SES delivery or dry run
  thresholds.py      business-threshold rules ("revenue down 20%")
  notify.py          Slack messages and the heartbeat ping
  main.py            pipeline, data-quality checks, CLI
lambda_function.py   AWS Lambda handler
scripts/
  generate_sample_data.py   fake store database
  build_samples.py          rebuilds samples/
  delivery_guard.py         missed-run backup: was this period already delivered?
infra/template.yaml  SAM: Lambda, EventBridge Scheduler, alarm
.github/workflows/   GitHub Actions cron alternative
tests/               pytest suite (offline)
samples/             example PDF, Excel, emails, screenshots
```

## Stack

Python · pandas · matplotlib · ReportLab · openpyxl · Claude API (`anthropic` SDK) · gspread (Google Sheets) ·
Frankfurter API (ECB rates) · Amazon SES · Slack incoming webhooks · AWS Lambda + EventBridge Scheduler (SAM) ·
GitHub Actions

## License

[MIT](LICENSE)
