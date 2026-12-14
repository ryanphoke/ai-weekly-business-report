# Automated Weekly Business Report with AI Summary (Emailed Every Monday)

Most teams have someone who spends Monday morning pulling last week's numbers into a spreadsheet,
pasting charts into a document and writing "Revenue was up 8%, mostly because of...". This project
does that job automatically.

Every Monday at 7:00 it:

1. pulls last week's orders from the store's sales database, plus daily exchange rates from a public API,
2. computes the key numbers (revenue, orders, average order value, top products, categories, markets) and the change vs. the week before,
3. draws the charts,
4. asks Claude to write a short executive summary from those numbers only, then checks every figure it wrote,
5. builds a **PDF** and an **Excel** report and **emails** them through Amazon SES.

If a data source is down or its data looks incomplete, nobody gets a misleading report: the run sends an
**alert email** that names the source that failed instead.

| The Monday email | When a data source fails |
|---|---|
| ![Report email](samples/email_report_screenshot.png) | ![Alert email, as received in Gmail via Amazon SES](samples/email_alert_gmail.png) |

Sample output in this repo: [`samples/sample_report.pdf`](samples/sample_report.pdf) ·
[`samples/sample_report.xlsx`](samples/sample_report.xlsx) · the raw emails as `.eml` files.

---

## How it works

```mermaid
flowchart LR
    S[EventBridge Scheduler<br/>or GitHub Actions cron<br/>Mon 07:00] --> L[Python job]
    DB[(Sales database<br/>SQLite)] --> L
    FX[Frankfurter API<br/>ECB exchange rates] --> L
    L --> Q{Data checks pass?}
    Q -- no --> A[Alert email via SES]
    Q -- yes --> M[Metrics<br/>pandas] --> C[Charts<br/>matplotlib]
    M --> AI[Summary<br/>Claude API] --> G{Every number<br/>in the fact sheet?}
    G -- no, after 1 retry --> F[Automated summary]
    G -- yes --> R
    F --> R[PDF + Excel<br/>ReportLab, openpyxl]
    C --> R --> E[Report email via SES]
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
- **KPI tiles**: revenue, orders, average order value, units, customers, new customers, refund rate and
  best day, each with ▲/▼ week-over-week change and last week's value.
- **Charts**: daily revenue vs. the same day last week, top 5 products, and revenue change by category.
- **Tables**: top products, categories and markets, each with last week and % change.
- **Method note**: how revenue is defined, and the exchange rates used.
- **Excel**: the same tables as separate sheets, a live-formula KPI table, the charts, and every order line
  of the week (local price, rate-converted USD total) so anyone can check a number.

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
| No orders this week, or the comparison week is empty | Alert email ("nightly sync may not have run") |
| Data is stale: the newest order is before the end of the week | Alert email |
| A day in the week has zero orders (partial load) | Alert email listing the missing days |
| Exchange-rate API down, timing out, HTTP error, missing currency | Alert email, no report (revenue would be wrong) |
| Claude API unavailable or the summary fails the number check | Report still sent, with the automated summary, labelled |
| The alert email itself can't be sent | The Lambda invocation fails; a CloudWatch alarm on Lambda errors fires |

Try the alert path locally:

```bash
python -m report.main --simulate-failure fx      # exchange-rate API unreachable
python -m report.main --simulate-failure db      # database missing
python -m report.main --simulate-failure stale   # a week the database doesn't cover yet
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

Output lands in `output/week-ending-YYYY-MM-DD/`: the PDF, the Excel file, the chart PNGs, the exact
email as `report_email.eml`, and `report_email_preview.html`, which you can open in a browser.

**AI summary.** Copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY` (from the
[Claude Console](https://platform.claude.com/)). Without a key, everything still works and the
report uses the automated summary. The default model is `claude-opus-5-5`; change it with `ANTHROPIC_MODEL`.

**Options**

```bash
python -m report.main --week-ending 2026-11-29   # a specific week (must be a Sunday)
python -m report.main --no-ai                    # skip Claude
python -m report.main --send                     # actually email through SES
```

**Tests** (offline; no API keys or network needed):

```bash
pip install pytest
pytest -q
```

The tests cover the metric math and currency conversion, the number-grounding check, Claude's
retry and fallback (using a fake client), a full successful run, and every alert path.

**Regenerate the showcase files** in `samples/` (Chrome or Edge is needed for the screenshots):

```bash
python scripts/build_samples.py
```

---

## Deploy

Choose one scheduler. Both use the same code.

### Option A: GitHub Actions (simplest)

[`.github/workflows/weekly-report.yml`](.github/workflows/weekly-report.yml) runs on a Monday cron
(`17 12 * * 1`, which is 07:17 in New York in winter). It runs the tests, builds the report, emails it,
and keeps the PDF, Excel and charts as a build artifact for 30 days. You can also run it by hand from
the **Actions** tab, with an optional week, a send toggle and a failure simulation.

> **Reliability:** GitHub runs scheduled workflows on a best-effort basis. Runs can start late, and
> under heavy load (especially on the hour) a run can be skipped; the cron sits at :17 past the hour for
> that reason. Option A suits a demo or an internal team. When a client needs the email every Monday
> without fail, use Option B: EventBridge Scheduler is a managed AWS service, and the CloudWatch
> alarm reports any failed run.

Repository settings:

| Kind | Name | Value |
|---|---|---|
| Secret | `ANTHROPIC_API_KEY` | Claude API key |
| Secret | `AWS_ROLE_ARN` | IAM role the workflow assumes through GitHub OIDC (needs `ses:SendRawEmail`) |
| Variable | `REPORT_FROM_EMAIL` | SES-verified sender |
| Variable | `REPORT_TO_EMAILS` | comma-separated recipients |
| Variable | `ALERT_TO_EMAILS` | optional; defaults to the recipients |
| Variable | `AWS_REGION` | e.g. `us-east-1` |

When you write the role's trust policy, match the `sub` claim GitHub actually sends. Repos may get
the ID-based form `repo:OWNER@OWNER_ID/REPO@REPO_ID:ref:refs/heads/main` rather than
`repo:OWNER/REPO:ref:refs/heads/main`. If the workflow fails with *Not authorized to perform
sts:AssumeRoleWithWebIdentity*, look up the failed `AssumeRoleWithWebIdentity` event in CloudTrail;
its `userName` is the exact value to put in the trust policy.

### Option B: AWS Lambda + EventBridge Scheduler (SAM)

[`infra/template.yaml`](infra/template.yaml) deploys:

- the function as a **container image** (pandas and matplotlib come close to Lambda's 250 MB limit for zip packages),
- an **EventBridge Scheduler** cron, `cron(0 7 ? * MON *)` in `America/New_York`, so daylight saving time is handled,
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
```

`DemoMode=true` (the default) regenerates the fake database inside the function on every run, so
"last week" always has data. For a real store, set it to `false` and point `SALES_DB_PATH`, or the
`load_sales()` query, at the real source.

### Amazon SES setup

New SES accounts start in the **sandbox**: you can send only **to and from verified addresses**, which
is fine for a demo.

1. In the SES console, open **Verified identities** and verify the sender address, plus each recipient while you're in the sandbox.
2. Use the same region as `AWS_REGION`.
3. To email arbitrary recipients, request production access in the SES console.

The email is sent as a raw MIME message: an HTML body with the chart embedded inline, a plain-text
fallback, and the PDF and Excel files attached.

---

## Re-running a week

After an alert, fix the source, then re-run the same week:

```bash
python -m report.main --week-ending 2026-11-29 --send
# GitHub Actions: "Run workflow" with week_ending set
# Lambda: invoke with {"week_ending": "2026-11-29"}
```

---

## Configuration

All settings are environment variables. See [`.env.example`](.env.example).

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | | Claude API key. Without it, the automated summary is used |
| `ANTHROPIC_MODEL` | `claude-opus-5-5` | Model that writes the summary |
| `AI_SUMMARY_ENABLED` | `true` | Turn the AI summary off |
| `SALES_DB_PATH` | `data/store.db` | Sales database |
| `REPORT_CURRENCY` | `USD` | Currency the report is in |
| `FX_API_URL` | `https://api.frankfurter.dev/v1` | Exchange-rate API |
| `EMAIL_ENABLED` | `false` | Send through SES. When false, the `.eml` and preview are only saved |
| `REPORT_FROM_EMAIL` / `REPORT_TO_EMAILS` / `ALERT_TO_EMAILS` | | Addresses (comma-separated lists) |
| `AWS_REGION` | `us-east-1` | SES region |
| `MAKE_PDF` / `MAKE_EXCEL` | `true` | Which attachments to build |
| `MIN_ORDERS_PER_WEEK` | `1` | Below this many orders, alert instead of reporting |

## Project layout

```
report/
  config.py          settings from environment variables
  data_sources.py    sales DB loader, exchange-rate client, currency conversion, DataSourceError
  metrics.py         KPIs, daily, products, categories, markets, and the fact sheet for the AI
  charts.py          matplotlib charts
  summary.py         Claude summary, number-grounding check, retry, template fallback
  pdf_report.py      ReportLab PDF
  excel_report.py    openpyxl workbook
  emailer.py         report and alert emails, SES delivery or dry run
  main.py            pipeline, data-quality checks, CLI
lambda_function.py   AWS Lambda handler
scripts/
  generate_sample_data.py   fake store database
  build_samples.py          rebuilds samples/
infra/template.yaml  SAM: Lambda, EventBridge Scheduler, alarm
.github/workflows/   GitHub Actions cron alternative
tests/               pytest suite (offline)
samples/             example PDF, Excel, emails, screenshots
```

## Stack

Python · pandas · matplotlib · ReportLab · openpyxl · Claude API (`anthropic` SDK) ·
Frankfurter API (ECB rates) · Amazon SES · AWS Lambda + EventBridge Scheduler (SAM) · GitHub Actions

## License

[MIT](LICENSE)
