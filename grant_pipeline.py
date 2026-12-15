#!/usr/bin/env python3
"""Validate and score a Federal and SLED grant pipeline CSV.

Zero dependencies. Python 3.10+ standard library only.

Reads a grant opportunity CSV, validates every row, computes eligibility-fit
weighted pipeline value and deadline buckets, then writes an enriched CSV, a
Markdown summary or JSON. The optional ``serve`` command exposes the same rows
over a local read-only HTTP API.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

FIT_ORDER = ("HIGH", "MEDIUM", "LOW")
FIT_WEIGHTS = {"HIGH": Decimal("1.0"), "MEDIUM": Decimal("0.5"), "LOW": Decimal("0.2")}
STAGES = ("prospect", "qualify", "drafting", "internal_review", "submitted",
          "awarded", "declined", "closed")
CLOSED_STAGES = ("awarded", "declined", "closed")
DEADLINE_BUCKETS = ("overdue", "due_7", "due_30", "due_60", "due_90", "later")
REQUIRED_COLUMNS = ("grant_id", "opportunity_title", "agency_level",
                    "award_ceiling_usd", "deadline_date", "eligibility_fit")
OPTIONAL_COLUMNS = ("stage", "owner", "last_updated")
COMPUTED_COLUMNS = ("fit_weight", "weighted_award_usd", "days_to_deadline",
                    "deadline_bucket", "days_since_update", "flags")
MONEY_COLUMNS = ("award_ceiling_usd", "weighted_award_usd")
CENT = Decimal("0.01")
ONE = Decimal("1")


class PipelineError(ValueError):
    """A validation error with one or more line-numbered messages."""

    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("\n".join(self.errors))


def _decimal(value) -> Decimal:
    text = str(value if value is not None else "").strip().replace("$", "").replace(",", "")
    if text == "":
        raise InvalidOperation("blank")
    try:
        return Decimal(text)
    except InvalidOperation:
        raise InvalidOperation(text) from None


def _money(value: Decimal) -> str:
    return str(value.quantize(CENT, rounding=ROUND_HALF_UP))


def _date(value, field: str, line: int) -> date:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"line {line}: {field} is required")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"line {line}: {field} is not a YYYY-MM-DD date") from None


def deadline_bucket(days: int) -> str:
    if days < 0:
        return "overdue"
    if days <= 7:
        return "due_7"
    if days <= 30:
        return "due_30"
    if days <= 60:
        return "due_60"
    if days <= 90:
        return "due_90"
    return "later"


def score_row(row: dict, line: int, *, as_of: date, stale_days: int) -> dict:
    """Validate one input row and return it with the computed columns appended."""
    errors = []
    grant_id = str(row.get("grant_id") or "").strip()
    title = str(row.get("opportunity_title") or "").strip()
    agency_level = str(row.get("agency_level") or "").strip()
    if not grant_id:
        errors.append(f"line {line}: grant_id is required")
    if not title:
        errors.append(f"line {line}: opportunity_title is required")
    if not agency_level:
        errors.append(f"line {line}: agency_level is required")

    raw_award = row.get("award_ceiling_usd")
    missing_amount = str(raw_award or "").strip() == ""
    award = Decimal("0")
    if not missing_amount:
        try:
            award = _decimal(raw_award)
        except InvalidOperation:
            errors.append(f"line {line}: award_ceiling_usd is not a number ({raw_award!r})")
            award = None
        if award is not None and award < 0:
            errors.append(f"line {line}: award_ceiling_usd cannot be negative")
            award = None

    deadline = None
    try:
        deadline = _date(row.get("deadline_date"), "deadline_date", line)
    except ValueError as exc:
        errors.append(str(exc))

    fit = str(row.get("eligibility_fit") or "").strip().upper() or "UNKNOWN"
    fit_weight = FIT_WEIGHTS.get(fit, Decimal("0"))
    stage = str(row.get("stage") or "").strip().lower() or "prospect"

    last_updated = None
    raw_updated = str(row.get("last_updated") or "").strip()
    if raw_updated:
        try:
            last_updated = date.fromisoformat(raw_updated)
        except ValueError:
            errors.append(f"line {line}: last_updated is not a YYYY-MM-DD date")

    if errors:
        raise PipelineError(errors)

    weighted = award * fit_weight
    days_to_deadline = (deadline - as_of).days
    bucket = deadline_bucket(days_to_deadline)
    days_since_update = ""
    if last_updated is not None:
        days_since_update = str((as_of - last_updated).days)

    flags = []
    if bucket == "overdue":
        flags.append("overdue")
    elif bucket == "due_7":
        flags.append("due_7")
    elif bucket == "due_30":
        flags.append("due_30")
    if missing_amount:
        flags.append("missing_amount")
    if fit not in FIT_WEIGHTS:
        flags.append("unknown_eligibility_fit")
    if stage not in STAGES:
        flags.append("unknown_stage")
    if last_updated is not None and stage not in CLOSED_STAGES and int(days_since_update) > stale_days:
        flags.append("stale_update")

    scored = dict(row)
    scored.update({
        "award_ceiling_usd": _money(award),
        "deadline_date": deadline.isoformat(),
        "eligibility_fit": fit,
        "stage": stage,
        "last_updated": last_updated.isoformat() if last_updated else "",
        "fit_weight": str(fit_weight),
        "weighted_award_usd": _money(weighted),
        "days_to_deadline": str(days_to_deadline),
        "deadline_bucket": bucket,
        "days_since_update": days_since_update,
        "flags": ",".join(flags),
    })
    return scored


def load_pipeline(csv_path: Path, *, as_of: date, stale_days: int) -> list[dict]:
    """Read and score a grant CSV. Raises PipelineError listing every bad row."""
    try:
        text = Path(csv_path).read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise PipelineError([f"cannot read {csv_path}: {exc}"]) from None
    reader = csv.DictReader(text.splitlines())
    if not reader.fieldnames:
        raise PipelineError(["CSV has no header row"])
    fields = [name.strip() for name in reader.fieldnames]
    if fields != list(reader.fieldnames):
        raise PipelineError(["CSV header has leading or trailing whitespace"])
    missing = [name for name in REQUIRED_COLUMNS if name not in reader.fieldnames]
    if missing:
        raise PipelineError(["missing required column(s): " + ", ".join(missing)])
    rows = list(reader)
    errors = []
    seen = set()
    output = []
    for index, row in enumerate(rows, start=2):
        if not any(str(value or "").strip() for value in row.values()):
            continue
        grant_id = str(row.get("grant_id") or "").strip()
        if grant_id and grant_id in seen:
            errors.append(f"line {index}: duplicate grant_id {grant_id!r}")
            continue
        if grant_id:
            seen.add(grant_id)
        try:
            output.append(score_row(row, index, as_of=as_of, stale_days=stale_days))
        except PipelineError as exc:
            errors.extend(exc.errors)
    if errors:
        raise PipelineError(errors)
    return output


def _sum_money(rows: list[dict], field: str) -> Decimal:
    return sum((Decimal(row[field]) for row in rows), Decimal("0"))


def _ordered_keys(observed, canonical):
    keys = [key for key in canonical if key in observed]
    keys.extend(sorted(key for key in observed if key not in canonical))
    return keys


def summarize(rows: list[dict], *, as_of: date, stale_days: int) -> dict:
    flag_counts = Counter()
    for row in rows:
        for flag in row["flags"].split(","):
            if flag:
                flag_counts[flag] += 1

    buckets = Counter(row["deadline_bucket"] for row in rows)
    by_fit = {}
    by_agency = {}
    by_stage = {}
    for row in rows:
        fit = row["eligibility_fit"]
        agency = row["agency_level"]
        stage = row["stage"]
        for group, key in ((by_fit, fit), (by_agency, agency), (by_stage, stage)):
            entry = group.setdefault(key, {"count": 0, "award_ceiling_usd": Decimal("0"),
                                           "weighted_usd": Decimal("0")})
            entry["count"] += 1
            entry["award_ceiling_usd"] += Decimal(row["award_ceiling_usd"])
            entry["weighted_usd"] += Decimal(row["weighted_award_usd"])

    def finish(group, order):
        out = {}
        for key in _ordered_keys(group, order):
            entry = group[key]
            out[key] = {
                "count": entry["count"],
                "award_ceiling_usd": float(entry["award_ceiling_usd"]),
                "weighted_usd": float(entry["weighted_usd"]),
            }
        return out

    overdue_rows = [row for row in rows if row["deadline_bucket"] == "overdue"]
    return {
        "opportunities": len(rows),
        "total_award_ceiling_usd": float(_sum_money(rows, "award_ceiling_usd")),
        "weighted_pipeline_usd": float(_sum_money(rows, "weighted_award_usd")),
        "overdue_count": len(overdue_rows),
        "overdue_award_ceiling_usd": float(_sum_money(overdue_rows, "award_ceiling_usd")),
        "due_7_count": buckets.get("due_7", 0),
        "due_30_count": buckets.get("due_30", 0),
        "due_60_count": buckets.get("due_60", 0),
        "due_90_count": buckets.get("due_90", 0),
        "later_count": buckets.get("later", 0),
        "flags": dict(sorted(flag_counts.items())),
        "by_fit": finish(by_fit, FIT_ORDER),
        "by_agency_level": finish(by_agency, ()),
        "by_stage": finish(by_stage, STAGES),
        "stale_days": stale_days,
        "as_of": as_of.isoformat(),
    }


def summary_markdown(summary: dict) -> str:
    def money(key):
        return f"${summary[key]:,.2f}"

    lines = [
        "# Federal and SLED Grant Pipeline Summary",
        "",
        f"- As of: {summary['as_of']}",
        f"- Opportunities: {summary['opportunities']}",
        f"- Total award ceiling: {money('total_award_ceiling_usd')}",
        f"- Weighted pipeline (eligibility-fit weighted): {money('weighted_pipeline_usd')}",
        f"- Overdue: {summary['overdue_count']} ({money('overdue_award_ceiling_usd')})",
        f"- Due within 7 days: {summary['due_7_count']}",
        f"- Due in 8 to 30 days: {summary['due_30_count']}",
        f"- Due in 31 to 60 days: {summary['due_60_count']}",
        f"- Due in 61 to 90 days: {summary['due_90_count']}",
        f"- Due after 90 days: {summary['later_count']}",
        "",
        "## By eligibility fit",
        "",
        "| Fit | Opportunities | Award ceiling | Weighted value |",
        "| --- | ---: | ---: | ---: |",
    ]
    for fit, entry in summary["by_fit"].items():
        weight = FIT_WEIGHTS.get(fit, Decimal("0"))
        lines.append(f"| {fit} | {entry['count']} | ${entry['award_ceiling_usd']:,.2f} | "
                     f"${entry['weighted_usd']:,.2f} |")
    lines.extend([
        "",
        "## By agency level",
        "",
        "| Agency level | Opportunities | Award ceiling | Weighted value |",
        "| --- | ---: | ---: | ---: |",
    ])
    for agency, entry in summary["by_agency_level"].items():
        lines.append(f"| {agency} | {entry['count']} | ${entry['award_ceiling_usd']:,.2f} | "
                     f"${entry['weighted_usd']:,.2f} |")
    lines.extend([
        "",
        "## By stage",
        "",
        "| Stage | Opportunities | Award ceiling | Weighted value |",
        "| --- | ---: | ---: | ---: |",
    ])
    for stage, entry in summary["by_stage"].items():
        lines.append(f"| {stage} | {entry['count']} | ${entry['award_ceiling_usd']:,.2f} | "
                     f"${entry['weighted_usd']:,.2f} |")
    lines.extend(["", "## Flags", ""])
    if summary["flags"]:
        lines.extend(f"- {flag}: {count}" for flag, count in summary["flags"].items())
    else:
        lines.append("- none")
    lines.append("")
    return "\n".join(lines)


def rows_to_csv(rows: list[dict], fieldnames: list[str] | None = None) -> str:
    from io import StringIO

    if not rows:
        return ""
    base = fieldnames or [name for name in rows[0].keys() if name not in COMPUTED_COLUMNS]
    names = list(base) + [name for name in COMPUTED_COLUMNS if name in rows[0]]
    out = StringIO()
    writer = csv.DictWriter(out, fieldnames=names, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({name: row.get(name, "") for name in names})
    return out.getvalue()


def row_to_json(row: dict) -> dict:
    out = {}
    for key, value in row.items():
        if key in MONEY_COLUMNS:
            text = str(value or "").strip()
            out[key] = round(float(Decimal(text)), 2) if text else None
        elif key == "fit_weight":
            out[key] = float(Decimal(str(value or "0")))
        elif key in ("days_to_deadline", "days_since_update"):
            text = str(value or "").strip()
            out[key] = int(text) if text else None
        else:
            out[key] = value
    return out


def input_schema() -> dict:
    return {
        "title": "Federal and SLED Grant Opportunity Row",
        "type": "object",
        "required": list(REQUIRED_COLUMNS),
        "properties": {
            "grant_id": {"type": "string", "description": "Unique opportunity identifier."},
            "opportunity_title": {"type": "string", "description": "Grant or NOFO title."},
            "agency_level": {"type": "string",
                             "description": "Agency and level, for example Federal (NTIA), State (CA) or Local (TX)."},
            "award_ceiling_usd": {"type": "number", "minimum": 0,
                                  "description": "Maximum award in USD. Blank is treated as 0 and flagged missing_amount."},
            "deadline_date": {"type": "string", "format": "date",
                              "description": "YYYY-MM-DD submission deadline."},
            "eligibility_fit": {"type": "string", "enum": ["HIGH", "MEDIUM", "LOW"],
                                "description": "Fit label. HIGH weighs 1.0, MEDIUM 0.5, LOW 0.2."},
            "stage": {"type": "string", "enum": list(STAGES), "default": "prospect",
                      "description": "Pipeline stage. An unknown stage is flagged."},
            "owner": {"type": "string", "description": "Capture lead or owner."},
            "last_updated": {"type": "string", "format": "date",
                             "description": "YYYY-MM-DD last pipeline update date."},
        },
    }


def _options(args) -> dict:
    as_of = date.today() if not args.as_of else date.fromisoformat(args.as_of)
    return {"as_of": as_of, "stale_days": int(args.stale_days)}


def _validate_options(opts: dict) -> None:
    if opts["stale_days"] < 1:
        raise PipelineError(["--stale-days must be at least 1"])


def _load_or_report(csv_path: Path, args, prog: str):
    parser_opts = argparse.ArgumentParser(prog=prog, add_help=False)
    _ = parser_opts
    try:
        opts = _options(args)
        _validate_options(opts)
        return opts, load_pipeline(csv_path, **opts)
    except (PipelineError, ValueError) as exc:
        for line in getattr(exc, "errors", [str(exc)]):
            print(line, file=sys.stderr)
        return None, None


def audit_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="grant_pipeline.py",
        description="Validate and score a Federal and SLED grant pipeline CSV.")
    parser.add_argument("csv_path", help="Grant pipeline CSV to score.")
    parser.add_argument("--csv", dest="out_csv", help="Write the enriched CSV to this path.")
    parser.add_argument("--md", dest="out_md", help="Write the Markdown summary to this path.")
    parser.add_argument("--json", dest="out_json", help="Write scored opportunities and summary as JSON.")
    parser.add_argument("--stale-days", type=int, default=14,
                        help="Days without an update before stale_update (default 14).")
    parser.add_argument("--as-of", default="", help="Override today's date as YYYY-MM-DD.")
    parser.add_argument("--quiet", action="store_true", help="Do not print the Markdown summary.")
    args = parser.parse_args(argv)
    opts, rows = _load_or_report(Path(args.csv_path), args, parser.prog)
    if rows is None:
        return 2
    summary = summarize(rows, **opts)
    md = summary_markdown(summary)
    if args.out_csv:
        path = Path(args.out_csv)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rows_to_csv(rows), encoding="utf-8")
    if args.out_md:
        path = Path(args.out_md)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(md, encoding="utf-8")
    if args.out_json:
        path = Path(args.out_json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"summary": summary,
                                    "grants": [row_to_json(r) for r in rows]}, indent=2) + "\n",
                        encoding="utf-8")
    if not args.quiet:
        print(md, end="")
    return 0


def make_handler(rows: list[dict], summary: dict):
    by_id = {str(row.get("grant_id") or ""): row for row in rows}

    class Handler(BaseHTTPRequestHandler):
        server_version = "FederalSledGrantPipeline/1.0"

        def log_message(self, fmt, *args):  # keep stdout clean for scripts
            return

        def _send(self, code: int, payload: dict) -> None:
            body = json.dumps(payload, indent=2).encode("utf-8") + b"\n"
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            path = urlparse(self.path).path
            if path == "/health":
                return self._send(200, {"status": "ok"})
            if path == "/grants":
                return self._send(200, {"count": len(rows),
                                        "grants": [row_to_json(r) for r in rows]})
            if path == "/summary":
                return self._send(200, summary)
            if path == "/schema":
                return self._send(200, input_schema())
            if path.startswith("/grants/"):
                grant_id = unquote(path[len("/grants/"):])
                row = by_id.get(grant_id)
                if row is None:
                    return self._send(404, {"error": "grant_not_found", "grant_id": grant_id})
                return self._send(200, row_to_json(row))
            return self._send(404, {"error": "not_found", "path": path})

    return Handler


def serve_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="grant_pipeline.py serve",
        description="Serve scored grant pipeline rows over a local read-only HTTP API.")
    parser.add_argument("csv_path", help="Grant pipeline CSV to score.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--stale-days", type=int, default=14)
    parser.add_argument("--as-of", default="")
    args = parser.parse_args(argv)
    opts, rows = _load_or_report(Path(args.csv_path), args, parser.prog)
    if rows is None:
        return 2
    summary = summarize(rows, **opts)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(rows, summary))
    print(f"Serving {len(rows)} scored grants at http://{args.host}:{args.port}", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "serve":
        return serve_main(argv[1:])
    return audit_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
