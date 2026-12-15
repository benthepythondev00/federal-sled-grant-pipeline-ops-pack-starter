# Federal and SLED Grant Pipeline CLI

Validate and score a Federal and SLED grant pipeline CSV in one command. `grant_pipeline.py` is a zero-dependency Python 3.10+ CLI that checks every row, weights award ceilings by eligibility fit, sorts deadlines into overdue and 7, 30, 60 and 90 day buckets, flags stale records, and writes an enriched CSV, a Markdown summary or JSON. A local read-only HTTP API (`serve`) exposes the same scored rows for n8n, Postman or any script.

This is the free MIT starter for the [Federal & SLED Grant Pipeline Ops Pack](https://benthepythondev.gumroad.com/l/cjbfx?utm_source=github&utm_medium=oss_starter&utm_campaign=federal-sled-grant-pipeline-pack). The CLI covers validation, deadline triage and fit-weighted pipeline value for free. The paid pack adds the 500-row sample dataset, an importable 3-node n8n workflow, a Notion dashboard blueprint, an ROI calculator CSV and a quickstart setup file.

## Why use it

- **One command, no dependencies.** Python 3.10+ standard library only. No pip install, no account, no API key.
- **Fit-weighted pipeline value.** HIGH counts as 1.0, MEDIUM as 0.5 and LOW as 0.2, so a $2,000,000 low-fit opportunity does not dominate a $250,000 high-fit one.
- **Deadline buckets tied to a reference date.** Use `--as-of` to reproduce the same overdue, 7, 30, 60 and 90 day counts on any day or in CI.
- **Clean data before totals.** Duplicate IDs, bad dates, missing titles and negative numbers stop the run with the CSV line number before any output file is written. A blank award ceiling is treated as 0 and flagged instead of invented.
- **Local JSON API.** `grant_pipeline.py serve` exposes `/grants`, `/grants/{grant_id}`, `/summary`, `/schema` and `/health` for n8n, Postman or your own scripts.
- **Runs in CI.** The included GitHub Actions workflow scores a pipeline CSV on a schedule and uploads the CSV, Markdown summary and JSON as artifacts.

## Quick start

```bash
git clone https://github.com/benthepythondev00/federal-sled-grant-pipeline-ops-pack-starter.git
cd federal-sled-grant-pipeline-ops-pack-starter
python3 grant_pipeline.py examples/grants.csv --as-of 2026-12-15 --csv reports/audit.csv --md reports/summary.md
```

The command prints a Markdown summary below, writes `reports/audit.csv` with every computed column and saves the summary to `reports/summary.md`. The example file uses 12 fictional opportunities across federal, state and local agencies, so you can see the output before loading real records.

On the included example the summary reports:

```text
- Opportunities: 12
- Total award ceiling: $7,595,000.00
- Weighted pipeline (eligibility-fit weighted): $4,314,000.00
- Overdue: 1 ($1,250,000.00)
- Due within 7 days: 1
- Due in 8 to 30 days: 3
- Due in 31 to 60 days: 2
- Due in 61 to 90 days: 2
- Due after 90 days: 3
```

## Input CSV

The file needs a header row. Six columns are required; the rest are optional.

| Column | Required | Meaning |
| --- | --- | --- |
| `grant_id` | yes | Unique opportunity identifier. Duplicates are rejected. |
| `opportunity_title` | yes | Grant or NOFO title. |
| `agency_level` | yes | Agency and level, for example `Federal (NTIA)`, `State (California)` or `Local (Texas)`. |
| `award_ceiling_usd` | yes | Maximum award in USD. Blank is treated as 0 and flagged `missing_amount`; negatives are rejected. |
| `deadline_date` | yes | `YYYY-MM-DD` submission deadline. |
| `eligibility_fit` | yes | `HIGH`, `MEDIUM` or `LOW`. An unknown label gets weight 0 and a flag. |
| `stage` | no | One of `prospect`, `qualify`, `drafting`, `internal_review`, `submitted`, `awarded`, `declined`, `closed`. Default `prospect`. |
| `owner` | no | Capture lead or owner. |
| `last_updated` | no | `YYYY-MM-DD` date of the last pipeline update. Drives `days_since_update` and `stale_update`. |

Money may be a plain number (`250000`), a number with `$` or thousands commas (`$250,000`). Any extra columns you add are preserved in the enriched CSV.

## Formulas

| Column | Rule |
| --- | --- |
| `fit_weight` | `HIGH` = 1.0, `MEDIUM` = 0.5, `LOW` = 0.2, unknown = 0 |
| `weighted_award_usd` | `award_ceiling_usd * fit_weight` |
| `days_to_deadline` | `deadline_date - as_of` in days, negative when overdue |
| `deadline_bucket` | `overdue` below 0, `due_7` 0 to 7, `due_30` 8 to 30, `due_60` 31 to 60, `due_90` 61 to 90, `later` above 90 |
| `days_since_update` | `as_of - last_updated` in days, blank when `last_updated` is blank |
| `flags` | Comma-separated values from the table below |

Money columns round to 2 decimals. The summary adds total award ceiling, fit-weighted pipeline value, overdue count and ceiling, bucket counts, group tables by eligibility fit, agency level and stage, and a flag count.

## Flags

| Flag | Meaning |
| --- | --- |
| `overdue` | Deadline is before `--as-of`. |
| `due_7` | Deadline is 0 to 7 days from `--as-of`. |
| `due_30` | Deadline is 8 to 30 days from `--as-of`. |
| `missing_amount` | `award_ceiling_usd` was blank, so it was treated as 0. |
| `unknown_eligibility_fit` | Eligibility fit is not `HIGH`, `MEDIUM` or `LOW`, so weight is 0. |
| `unknown_stage` | Stage is not one of the eight canonical stages. |
| `stale_update` | `last_updated` is older than `--stale-days` and the stage is not `awarded`, `declined` or `closed`. |

## Options

| Option | Default | What it does |
| --- | --- | --- |
| `csv_path` | required | Grant pipeline CSV to score. |
| `--csv PATH` | not written | Write the enriched table. |
| `--md PATH` | not written | Write the Markdown summary. |
| `--json PATH` | not written | Write scored opportunities and summary as JSON. |
| `--stale-days N` | `14` | Days without an update before `stale_update`. |
| `--as-of YYYY-MM-DD` | today | Reference date for deadline and staleness math. |
| `--quiet` | off | Skip printing the Markdown summary. |

## Local HTTP API

Start a read-only server over your scored pipeline:

```bash
python3 grant_pipeline.py serve examples/grants.csv --port 8765 --as-of 2026-12-15
```

Then call it:

```bash
curl -sS http://127.0.0.1:8765/grants
curl -sS http://127.0.0.1:8765/grants/FSG-1001
curl -sS http://127.0.0.1:8765/summary
curl -sS http://127.0.0.1:8765/schema
curl -sS http://127.0.0.1:8765/health
```

The server binds to `127.0.0.1` by default. It has no authentication and is meant for local automation, not public hosting. The OpenAPI 3.1 spec is in [openapi-3.1.json](openapi-3.1.json) and the Postman Collection v2.1 is in [postman_collection.json](postman_collection.json). Open the public workspace at [postman.com/benthepythondev0/federal-and-sled-grant-pipeline-starter](https://www.postman.com/benthepythondev0/federal-and-sled-grant-pipeline-starter/overview), or import the collection, set `baseUrl` to your local server, and send the requests.

## Use it in a GitHub Action

Copy [.github/workflows/grant-audit.yml](.github/workflows/grant-audit.yml) into your repository, point `PIPELINE_CSV` at your own CSV, and run the workflow manually or on a schedule. It uploads the enriched CSV, the Markdown summary and the JSON as build artifacts.

## Verify

```bash
python3 -m unittest discover -s tests -v
```

## Limits

The sample rows are fictional and are not live grant opportunities. The CLI computes only from the CSV you supply. It does not search Grants.gov, state portals or private foundation databases, does not submit applications, and does not give legal or financial advice. Eligibility fit is a label you assign, not an automated legal determination. Confirm deadlines and eligibility on the official NOFO before applying.

## Paid pack

The [Federal & SLED Grant Pipeline Ops Pack](https://benthepythondev.gumroad.com/l/cjbfx?utm_source=github&utm_medium=oss_starter&utm_campaign=federal-sled-grant-pipeline-pack) is $89 one time with a 60-day money-back guarantee. It adds a 500-row sample dataset, a 3-node n8n workflow, a Notion dashboard blueprint, an ROI calculator CSV and a quickstart setup file. Landing page: [benthepythondev00.github.io/federal-sled-grant-pipeline-ops-pack](https://benthepythondev00.github.io/federal-sled-grant-pipeline-ops-pack/).
