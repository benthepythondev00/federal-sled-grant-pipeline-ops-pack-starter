"""Unit, CLI, API and asset tests for the Federal and SLED grant pipeline starter."""

from __future__ import annotations

import csv
import io
import json
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date
from decimal import Decimal
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import grant_pipeline as gp  # noqa: E402

EXAMPLES = ROOT / "examples" / "grants.csv"
AS_OF = date(2026, 12, 15)


def row(**overrides):
    base = {
        "grant_id": "T-1",
        "opportunity_title": "Test Grant",
        "agency_level": "Federal (Test)",
        "award_ceiling_usd": "100000",
        "deadline_date": "2027-01-14",
        "eligibility_fit": "HIGH",
        "stage": "prospect",
        "owner": "A. Tester",
        "last_updated": "2026-12-10",
    }
    base.update(overrides)
    return base


class ScoringTest(unittest.TestCase):
    def score(self, **overrides):
        return gp.score_row(row(**overrides), 2, as_of=AS_OF, stale_days=14)

    def test_deadline_bucket_boundaries(self):
        cases = {-1: "overdue", 0: "due_7", 7: "due_7", 8: "due_30", 30: "due_30",
                 31: "due_60", 60: "due_60", 61: "due_90", 90: "due_90", 91: "later"}
        for days, expected in cases.items():
            self.assertEqual(gp.deadline_bucket(days), expected)

    def test_fit_weights_and_weighted_award(self):
        cases = {"HIGH": "1.0", "MEDIUM": "0.5", "LOW": "0.2", "high": "1.0"}
        for fit, weight in cases.items():
            scored = self.score(eligibility_fit=fit, award_ceiling_usd="250,000")
            self.assertEqual(scored["eligibility_fit"], fit.upper())
            self.assertEqual(scored["fit_weight"], weight)
            expected = Decimal("250000") * Decimal(weight)
            self.assertEqual(scored["weighted_award_usd"], gp._money(expected))

    def test_days_to_deadline_and_flags(self):
        overdue = self.score(deadline_date="2026-12-10")
        self.assertEqual(overdue["days_to_deadline"], "-5")
        self.assertEqual(overdue["deadline_bucket"], "overdue")
        self.assertEqual(overdue["flags"], "overdue")
        due7 = self.score(deadline_date="2026-12-22")
        self.assertEqual(due7["flags"], "due_7")
        due30 = self.score(deadline_date="2027-01-14")
        self.assertEqual(due30["days_to_deadline"], "30")
        self.assertEqual(due30["flags"], "due_30")
        later = self.score(deadline_date="2027-05-01")
        self.assertEqual(later["flags"], "")

    def test_missing_amount_unknown_fit_unknown_stage_and_stale(self):
        scored = self.score(award_ceiling_usd="", eligibility_fit="MAYBE",
                            stage="mystery", last_updated="2026-11-01",
                            deadline_date="2027-05-01")
        self.assertEqual(scored["award_ceiling_usd"], "0.00")
        self.assertEqual(scored["fit_weight"], "0")
        self.assertEqual(scored["weighted_award_usd"], "0.00")
        self.assertEqual(scored["days_since_update"], "44")
        self.assertEqual(scored["flags"],
                         "missing_amount,unknown_eligibility_fit,unknown_stage,stale_update")

    def test_closed_stage_never_stale(self):
        scored = self.score(stage="awarded", last_updated="2026-01-01")
        self.assertNotIn("stale_update", scored["flags"])

    def test_extra_columns_preserved(self):
        scored = gp.score_row(dict(row(), notes="priority"), 2, as_of=AS_OF, stale_days=14)
        self.assertEqual(scored["notes"], "priority")


class ValidationTest(unittest.TestCase):
    def test_missing_required_column(self):
        with self.assertRaises(gp.PipelineError) as ctx:
            gp.load_pipeline(Path("/dev/null"), as_of=AS_OF, stale_days=14)
        self.assertIn("CSV has no header row", str(ctx.exception))

    def test_duplicate_grant_id_rejected(self):
        text = ("grant_id,opportunity_title,agency_level,award_ceiling_usd,deadline_date,eligibility_fit\n"
                "G-1,One,Federal,1000,2027-01-01,HIGH\n"
                "G-1,Two,Federal,2000,2027-01-02,HIGH\n")
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "grant_dup_test.csv"
            path.write_text(text, encoding="utf-8")
            with self.assertRaises(gp.PipelineError) as ctx:
                gp.load_pipeline(path, as_of=AS_OF, stale_days=14)
            self.assertIn("duplicate grant_id", str(ctx.exception))

    def test_bad_row_values_are_line_numbered(self):
        cases = [
            ({"award_ceiling_usd": "-5"}, "award_ceiling_usd cannot be negative"),
            ({"award_ceiling_usd": "abc"}, "award_ceiling_usd is not a number"),
            ({"deadline_date": "2027/01/01"}, "deadline_date is not a YYYY-MM-DD date"),
            ({"deadline_date": ""}, "deadline_date is required"),
            ({"last_updated": "not-a-date"}, "last_updated is not a YYYY-MM-DD date"),
            ({"grant_id": ""}, "grant_id is required"),
        ]
        for overrides, message in cases:
            with self.assertRaises(gp.PipelineError) as ctx:
                gp.score_row(row(**overrides), 7, as_of=AS_OF, stale_days=14)
            self.assertIn("line 7", str(ctx.exception))
            self.assertIn(message, str(ctx.exception))


class SummaryAndOutputTest(unittest.TestCase):
    def setUp(self):
        self.rows = gp.load_pipeline(EXAMPLES, as_of=AS_OF, stale_days=14)
        self.summary = gp.summarize(self.rows, as_of=AS_OF, stale_days=14)

    def test_sample_summary_matches_hand_calculation(self):
        self.assertEqual(self.summary["opportunities"], 12)
        self.assertEqual(self.summary["total_award_ceiling_usd"], 7595000.0)
        self.assertEqual(self.summary["weighted_pipeline_usd"], 4314000.0)
        self.assertEqual(self.summary["overdue_count"], 1)
        self.assertEqual(self.summary["overdue_award_ceiling_usd"], 1250000.0)
        self.assertEqual(self.summary["due_7_count"], 1)
        self.assertEqual(self.summary["due_30_count"], 3)
        self.assertEqual(self.summary["due_60_count"], 2)
        self.assertEqual(self.summary["due_90_count"], 2)
        self.assertEqual(self.summary["later_count"], 3)
        self.assertEqual(self.summary["by_fit"]["HIGH"]["count"], 5)
        self.assertEqual(self.summary["by_fit"]["HIGH"]["weighted_usd"], 2650000.0)
        self.assertEqual(self.summary["by_fit"]["MEDIUM"]["weighted_usd"], 1125000.0)
        self.assertEqual(self.summary["by_fit"]["LOW"]["weighted_usd"], 539000.0)
        self.assertEqual(self.summary["flags"],
                         {"due_30": 3, "due_7": 1, "overdue": 1, "stale_update": 2})

    def test_markdown_contains_calculated_values(self):
        md = gp.summary_markdown(self.summary)
        self.assertIn("# Federal and SLED Grant Pipeline Summary", md)
        self.assertIn("- Total award ceiling: $7,595,000.00", md)
        self.assertIn("- Weighted pipeline (eligibility-fit weighted): $4,314,000.00", md)
        self.assertIn("| HIGH | 5 | $2,650,000.00 | $2,650,000.00 |", md)
        self.assertIn("- stale_update: 2", md)

    def test_csv_output_preserves_extra_columns_and_adds_computed(self):
        rows = [gp.score_row(dict(row(), custom="keep me"), 2, as_of=AS_OF, stale_days=14)]
        out = gp.rows_to_csv(rows, fieldnames=[*gp.REQUIRED_COLUMNS, "stage", "owner",
                                               "last_updated", "custom"])
        parsed = list(csv.DictReader(io.StringIO(out)))
        self.assertEqual(parsed[0]["custom"], "keep me")
        self.assertEqual(parsed[0]["weighted_award_usd"], "100000.00")
        self.assertEqual(parsed[0]["deadline_bucket"], "due_30")
        self.assertEqual(parsed[0]["days_to_deadline"], "30")
        for column in gp.COMPUTED_COLUMNS:
            self.assertIn(column, parsed[0])

    def test_row_to_json_has_numeric_types(self):
        parsed = gp.row_to_json(self.rows[0])
        self.assertIsInstance(parsed["award_ceiling_usd"], float)
        self.assertIsInstance(parsed["fit_weight"], float)
        self.assertIsInstance(parsed["weighted_award_usd"], float)
        self.assertIsInstance(parsed["days_to_deadline"], int)


class CliTest(unittest.TestCase):
    def test_cli_writes_outputs_and_prints_summary(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            code = gp.main([str(EXAMPLES), "--as-of", "2026-12-15", "--csv", str(base / "audit.csv"),
                            "--md", str(base / "summary.md"), "--json", str(base / "summary.json"),
                            "--quiet"])
            self.assertEqual(code, 0)
            self.assertTrue((base / "audit.csv").is_file())
            self.assertIn("Weighted pipeline", (base / "summary.md").read_text(encoding="utf-8"))
            data = json.loads((base / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(data["summary"]["opportunities"], 12)
            self.assertEqual(len(data["grants"]), 12)

    def test_cli_invalid_csv_returns_2(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.csv"
            bad.write_text("grant_id,opportunity_title,agency_level,award_ceiling_usd,deadline_date,eligibility_fit\n"
                           "G-1,One,Federal,-1,2027-01-01,HIGH\n", encoding="utf-8")
            code = gp.main([str(bad), "--as-of", "2026-12-15", "--quiet"])
            self.assertEqual(code, 2)


class ApiTest(unittest.TestCase):
    def setUp(self):
        rows = gp.load_pipeline(EXAMPLES, as_of=AS_OF, stale_days=14)
        summary = gp.summarize(rows, as_of=AS_OF, stale_days=14)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), gp.make_handler(rows, summary))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def get(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_routes(self):
        status, health = self.get("/health")
        self.assertEqual((status, health), (200, {"status": "ok"}))
        status, listing = self.get("/grants")
        self.assertEqual(status, 200)
        self.assertEqual(listing["count"], 12)
        self.assertEqual(listing["grants"][0]["grant_id"], "FSG-1001")
        status, one = self.get("/grants/FSG-1002")
        self.assertEqual(status, 200)
        self.assertEqual(one["weighted_award_usd"], 250000.0)
        status, summary = self.get("/summary")
        self.assertEqual(status, 200)
        self.assertEqual(summary["weighted_pipeline_usd"], 4314000.0)
        status, schema = self.get("/schema")
        self.assertEqual(status, 200)
        self.assertEqual(schema["required"], list(gp.REQUIRED_COLUMNS))
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.get("/grants/NOPE")
        self.assertEqual(ctx.exception.code, 404)


class AssetTest(unittest.TestCase):
    def test_docs_and_specs_exist_and_parse(self):
        for name in ("README.md", "SKILL.md", "LICENSE", "llms.txt", "context7.json",
                     "apis.json", "openapi-3.1.json", "postman_collection.json",
                     "skills/federal-sled-grant-pipeline-ops-pack/SKILL.md"):
            self.assertTrue((ROOT / name).is_file(), name)
        openapi = json.loads((ROOT / "openapi-3.1.json").read_text(encoding="utf-8"))
        self.assertEqual(openapi["openapi"], "3.1.0")
        self.assertIn("/grants", openapi["paths"])
        self.assertIn("/grants/{grant_id}", openapi["paths"])
        self.assertIn("/summary", openapi["paths"])
        context = json.loads((ROOT / "context7.json").read_text(encoding="utf-8"))
        self.assertEqual(context["projectTitle"], "Federal and SLED Grant Pipeline CLI")
        apis = json.loads((ROOT / "apis.json").read_text(encoding="utf-8"))
        self.assertEqual(apis["specificationVersion"], "0.19")
        postman = json.loads((ROOT / "postman_collection.json").read_text(encoding="utf-8"))
        self.assertEqual(postman["info"]["schema"],
                         "https://schema.getpostman.com/json/collection/v2.1.0/collection.json")

    def test_readme_and_llms_link_paid_pack_and_starter(self):
        gumroad = "https://benthepythondev.gumroad.com/l/cjbfx"
        starter = "https://github.com/benthepythondev00/federal-sled-grant-pipeline-ops-pack-starter"
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        llms = (ROOT / "llms.txt").read_text(encoding="utf-8")
        self.assertIn(gumroad, readme)
        self.assertIn(starter, readme)
        self.assertIn(gumroad, llms)
        self.assertIn(starter, llms)

    def test_no_em_or_en_dashes_in_docs(self):
        for name in ("README.md", "SKILL.md", "llms.txt"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("\u2014", text, name)
            self.assertNotIn("\u2013", text, name)


if __name__ == "__main__":
    unittest.main()
