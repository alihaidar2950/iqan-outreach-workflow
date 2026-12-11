"""Regression gates for prospecting failures: fabricated readiness, stale queues, DNC."""
import copy
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

import automation_prospecting as ap


def fixture():
    return {
        "schema_version": 1, "campaign": "Synthetic test", "geography": "Test city",
        "owner": "Test operator", "queries": ["test service quote test city"],
        "candidates": [{
            "id": "test-business", "business_name": "Synthetic Test Business",
            "sector": "home service", "geography": "Test city", "website": "https://example.com",
            "phone": "613-555-0100", "contact_role": "Owner", "fit_reason": "One bounded intake flow",
            "delivery_scope": "low", "research_hold": False,
            "observed_fact": "The published process starts with a call.",
            "pain_hypothesis": "Could intake details require repeated clarification?",
            "validation_question": "How do you collect project details?",
            "call_opener": "I saw your process starts with a call. How does intake work?",
            "disqualify_if": "Already solved or no meaningful repeated burden",
            "counter_evidence": ["Actual software and volume are unknown"],
            "next_questions": ["What software do you use?"],
            "identity_evidence": ["i"], "phone_evidence": ["p"], "fact_evidence": ["w"],
            "evidence": [
                {"id": key, "kind": kind, "url": "https://example.com/contact", "observed_on": "2026-10-15", "method": "live_page", "observation": "Synthetic fixture only"}
                for key, kind in (("i", "identity"), ("p", "contact"), ("w", "workflow"))
            ],
            "pilot": {key: "Synthetic bounded workflow, staff approval and baseline needed" for key in ("workflow", "first_step", "ai_role", "deterministic_role", "measure", "prerequisites")},
        }],
    }


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.seed = self.root / "batch.json"
        self.ledger = self.root / "outcomes.jsonl"
        self.today = dt.date(2026, 10, 15)
        self.data = fixture()
        self.save()

    def save(self):
        self.seed.write_text(json.dumps(self.data), encoding="utf-8")

    def build(self, name="build"):
        out = self.root / name
        rows = ap.build(self.seed, self.ledger, out, self.today)
        return out, rows

    def test_complete_pipeline_and_tamper_detection(self):
        out, rows = self.build()
        self.assertEqual(ap.check(out), 1)
        self.assertEqual(rows[0]["verification_status"], "unverified")
        self.assertEqual(rows[0]["pain_status"], "hypothesis")
        (out / "briefs/test-business.md").write_text("unsupported diagnosis", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "differs from source"):
            ap.check(out)

    def test_dnc_survives_renamed_id_and_formatted_phone(self):
        out, _ = self.build()
        ap.record(self.seed, self.ledger, "test-business", "do_not_call", self.today, None, "Declined")
        with self.assertRaisesRegex(ValueError, "queue is stale"):
            ap.check(out)
        row = self.data["candidates"][0]
        row.update(id="renamed", website="https://different.example.org", phone="+1 (613) 555-0100")
        self.save()
        out, rows = self.build("suppressed")
        self.assertEqual(rows[0]["queue"], "suppressed")
        self.assertEqual(rows[0]["call_opener"], "")
        self.assertEqual(list((out / "briefs").iterdir()), [])
        self.assertNotIn("613) 555", (out / "CALL_QUEUE.md").read_text(encoding="utf-8"))
        self.assertEqual(ap.check(out), 1)
        with self.assertRaisesRegex(ValueError, "permanently suppressed"):
            ap.record(self.seed, self.ledger, "renamed", "callback", self.today, "2026-10-20", "Should be rejected")

    def test_reject_source_less_fact_and_fake_readiness(self):
        self.data["candidates"][0]["fact_evidence"] = ["nonexistent"]
        self.save()
        with self.assertRaisesRegex(ValueError, "missing/wrong-kind"):
            self.build()
        self.data = fixture()
        self.data["candidates"][0]["verification_status"] = "verified"
        self.save()
        with self.assertRaisesRegex(ValueError, "remain unverified"):
            self.build()

    def test_snippets_staleness_and_future_dates(self):
        for evidence in self.data["candidates"][0]["evidence"]:
            evidence["method"] = "search_snippet"
        self.save()
        _, rows = self.build("snippets")
        self.assertEqual(rows[0]["queue"], "research_hold")
        for evidence in self.data["candidates"][0]["evidence"]:
            evidence.update(method="live_page", observed_on="2026-08-01")
        self.save()
        _, rows = self.build("stale")
        self.assertEqual(rows[0]["queue"], "research_hold")
        self.data["candidates"][0]["evidence"][0]["observed_on"] = "2026-10-16"
        self.save()
        with self.assertRaisesRegex(ValueError, "future"):
            self.build("future")

    def test_own_testimonials_cannot_be_independent(self):
        self.data["candidates"][0]["evidence"].append({"id": "d", "kind": "demand", "url": "https://www.example.com/testimonials", "observed_on": "2026-10-15", "method": "live_page", "observation": "Self-published review", "strength": "independent"})
        self.save()
        with self.assertRaisesRegex(ValueError, "self_reported"):
            self.build()

    def test_duplicate_domain_and_output_overwrite(self):
        row = copy.deepcopy(self.data["candidates"][0])
        row.update(id="duplicate", website="https://www.example.com/another-page", phone="613-555-0101")
        self.data["candidates"].append(row)
        self.save()
        out, rows = self.build()
        self.assertEqual(len(rows), 1)
        self.assertEqual(ap.read_json(out / "manifest.json")["duplicates"], ["duplicate"])
        self.assertEqual(ap.check(out), 1)
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.build()

    def test_callback_waits_until_due_and_closed_exits_queue(self):
        with self.assertRaisesRegex(ValueError, "requires --followup-on"):
            ap.record(self.seed, self.ledger, "test-business", "callback", self.today, None, "")
        ap.record(self.seed, self.ledger, "test-business", "callback", self.today, "2026-10-20", "Owner requested callback")
        _, rows = self.build("waiting")
        self.assertEqual(rows[0]["queue"], "scheduled")
        self.today = dt.date(2026, 10, 20)
        _, rows = self.build("due")
        self.assertEqual(rows[0]["queue"], "human_review")
        ap.record(self.seed, self.ledger, "test-business", "discovery_booked", self.today, None, "Agreed discovery")
        out, rows = self.build("closed")
        self.assertEqual(rows[0]["queue"], "closed")
        self.assertEqual(list((out / "briefs").iterdir()), [])
        self.assertEqual(ap.check(out), 1)


if __name__ == "__main__":
    unittest.main()
