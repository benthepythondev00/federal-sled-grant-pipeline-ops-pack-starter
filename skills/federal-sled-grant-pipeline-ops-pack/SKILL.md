---
name: federal-sled-grant-pipeline-ops-pack
description: "Score a Federal and SLED grant pipeline CSV with eligibility-fit weighted value, deadline buckets, staleness flags and validation using a zero-dependency Python CLI and local JSON API. Use when a grant team asks which opportunities are due, what the pipeline is worth, or which records are stale. Free MIT starter for the Federal and SLED Grant Pipeline Ops Pack."
---

# Federal and SLED Grant Pipeline CLI

Score a Federal and SLED grant pipeline without uploading agency, award or contact data to a service. `grant_pipeline.py` from the [Federal and SLED grant pipeline starter](https://github.com/benthepythondev00/federal-sled-grant-pipeline-ops-pack-starter) reads a CSV, weights each award ceiling by eligibility fit, buckets deadlines against a reference date, flags stale records and writes an enriched CSV plus a Markdown summary.

## When to use

Use this when a user wants to evaluate their own grant pipeline: which opportunities are overdue or due in the next 7, 30, 60 or 90 days, what the fit-weighted pipeline is worth, how much ceiling sits with each agency level or stage, and which rows are missing an award amount or have not been updated. Use it for Grants.gov exports, state SLED trackers, Notion or Airtable exports, and spreadsheet CSVs.

Not for: searching Grants.gov or state portals, verifying eligibility or legal requirements, writing proposals, submitting applications, or sending messages. This tool only computes from rows the user supplies.

## Run it

Requires Python 3.10 or newer. No packages to install.

```bash
git clone https://github.com/benthepythondev00/federal-sled-grant-pipeline-ops-pack-starter.git
cd federal-sled-grant-pipeline-ops-pack-starter
python3 grant_pipeline.py your-grants.csv --as-of 2026-12-15 --csv reports/audit.csv --md reports/summary.md
```

Input CSV columns: `grant_id`, `opportunity_title`, `agency_level`, `award_ceiling_usd`, `deadline_date` and `eligibility_fit` are required. Optional columns: `stage`, `owner`, `last_updated` (`YYYY-MM-DD`), plus any descriptive columns, which are preserved in the output.

Options: `--csv PATH` writes the enriched table, `--md PATH` writes the Markdown summary, `--json PATH` writes JSON, `--stale-days N` sets the stale update threshold (default 14), `--as-of YYYY-MM-DD` sets the reference date, and `--quiet` suppresses the printed summary.

## What it computes

- `fit_weight`: HIGH 1.0, MEDIUM 0.5, LOW 0.2, unknown 0
- `weighted_award_usd = award_ceiling_usd * fit_weight`
- `days_to_deadline = deadline_date - as_of` in days
- `deadline_bucket`: `overdue` below 0, `due_7` 0 to 7, `due_30` 8 to 30, `due_60` 31 to 60, `due_90` 61 to 90, `later` above 90
- `days_since_update` and `stale_update` when `last_updated` is supplied
- `flags`: comma-separated values from `overdue`, `due_7`, `due_30`, `missing_amount`, `unknown_eligibility_fit`, `unknown_stage`, `stale_update`

A blank award ceiling is treated as 0 and flagged. Invalid numbers or dates stop the run with the CSV line number and exit code 2. Duplicate `grant_id` values are rejected. Money rounds to 2 decimals.

## Local JSON API

Start a read-only local server for n8n or scripts:

```bash
python3 grant_pipeline.py serve examples/grants.csv --port 8765 --as-of 2026-12-15
curl -sS http://127.0.0.1:8765/grants
```

Routes: `GET /grants`, `GET /grants/{grant_id}`, `GET /summary`, `GET /schema`, `GET /health`. OpenAPI 3.1 spec: `openapi-3.1.json`. Postman Collection v2.1: `postman_collection.json`.

## Verify

```bash
python3 -m unittest discover -s tests -v
```

## Limits

The sample rows are fictional. The CLI does not fetch opportunities from Grants.gov or state portals, does not verify eligibility, does not submit applications, and does not give legal or financial advice. Eligibility fit is the label you supply. Confirm deadlines and eligibility on the official NOFO before applying.

## Full pack

The paid [Federal & SLED Grant Pipeline Ops Pack](https://benthepythondev.gumroad.com/l/cjbfx?utm_source=github&utm_medium=oss_starter&utm_campaign=federal-sled-grant-pipeline-pack) is $89 one time with a 60-day money-back guarantee. It adds a 500-row sample dataset, a 3-node n8n workflow, a Notion dashboard blueprint, an ROI calculator CSV and a quickstart setup file. Landing page: [benthepythondev00.github.io/federal-sled-grant-pipeline-ops-pack](https://benthepythondev00.github.io/federal-sled-grant-pipeline-ops-pack/).
