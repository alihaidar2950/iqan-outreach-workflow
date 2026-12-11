"""Offline tests for outreach_router.py (synthetic businesses only, no network)."""
import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOL = Path(__file__).with_name("outreach_router.py")
sys.path.insert(0, str(TOOL.parent))
import outreach_router as orr  # noqa: E402


def run(*args):
    p = subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, encoding="utf-8")
    return p.returncode, p.stdout, p.stderr


SEED = [
    {"business_name": "Example Grill", "website": "https://www.example-grill.test/", "instagram": "https://www.instagram.com/examplegrill",
     "email": "", "phone": "+1 613-555-0101", "niche": "restaurant", "city": "Testville", "rating": "4.7", "review_count": "900"},
    {"business_name": "Sample Bakery", "website": "https://sample-bakery.test/", "instagram": "", "email": "hello@sample-bakery.test",
     "phone": "+1 613-555-0102", "niche": "bakery", "city": "Testville", "rating": "4.9", "review_count": "120"},
    {"business_name": "Demo Shawarma", "website": "", "instagram": "", "email": "", "phone": "+1 613-555-0103",
     "niche": "shawarma", "city": "Testville", "rating": "4.8", "review_count": "250"},
    {"business_name": "Fine Pies", "website": "https://fine-pies.test/", "instagram": "https://www.instagram.com/finepies",
     "email": "info@fine-pies.test", "phone": "+1 613-555-0104", "niche": "restaurant", "city": "Testville", "rating": "4.9", "review_count": "300"},
]


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self.tmp.name) / "run"
        self.run_dir.mkdir()
        with (self.run_dir / "seed.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=orr.SEED_FIELDS, extrasaction="ignore")
            w.writeheader()
            w.writerows(SEED)

    def tearDown(self):
        self.tmp.cleanup()

    def prepare_and_fill(self, overrides=None):
        code, out, err = run("prepare", "--run", str(self.run_dir))
        self.assertEqual(code, 0, err)
        review = json.loads((self.run_dir / "review.json").read_text(encoding="utf-8"))
        fills = {
            "example-grill.test": {"verdict": "pitch", "verified_gap": "Menu is a PDF only", "evidence": ["site checked"],
                                   "messages": {"dm": "Hi! Your menu is a PDF only. Want a free preview of a real menu page?"}},
            "sample-bakery.test": {"verdict": "pitch", "verified_gap": "Orders are phone-only", "evidence": ["site checked"],
                                   "messages": {"email_subject": "Online pre-orders", "email_body": "Hi, orders are phone-only. Want a preview?"}},
            "name:demo-shawarma": {"verdict": "pitch", "verified_gap": "No website found", "evidence": ["search"],
                                   "messages": {"call_opener": "Hi, I couldn't find a website for you. Would one help?"}},
            "fine-pies.test": {"verdict": "skip", "verified_gap": "", "evidence": []},
        }
        fills.update(overrides or {})
        for b in review["businesses"]:
            f = fills[b["key"]]
            b.update({k: v for k, v in f.items() if k != "messages"})
            b["messages"].update(f.get("messages", {}))
        (self.run_dir / "review.json").write_text(json.dumps(review), encoding="utf-8")
        return review

    def test_routes_each_business_to_one_channel(self):
        self.prepare_and_fill()
        code, out, err = run("route", "--run", str(self.run_dir), "--as-of", "2026-11-22")
        self.assertEqual(code, 0, err)
        routed = json.loads((self.run_dir / "routed.json").read_text(encoding="utf-8"))
        channels = {b["key"]: b["channel"] for b in routed["businesses"]}
        self.assertEqual(channels, {"example-grill.test": "instagram_dm", "sample-bakery.test": "email",
                                    "name:demo-shawarma": "phone", "fine-pies.test": "skip"})
        page = (self.run_dir / "dm_list.html").read_text(encoding="utf-8")
        self.assertIn("https://ig.me/m/examplegrill", page)
        self.assertNotIn("finepies", page)
        self.assertIn("DRAFTS ONLY", (self.run_dir / "EMAIL_DRAFTS.md").read_text(encoding="utf-8"))

    def test_empty_verdict_blocks_route(self):
        run("prepare", "--run", str(self.run_dir))
        code, out, err = run("route", "--run", str(self.run_dir), "--as-of", "2026-11-22")
        self.assertEqual(code, 2)
        self.assertIn("set it to 'pitch' or 'skip'", err)
        self.assertFalse((self.run_dir / "dm_list.html").exists())

    def test_pitch_needs_gap_and_clean_message(self):
        self.prepare_and_fill({"example-grill.test": {"verdict": "pitch", "verified_gap": "", "evidence": [],
                                                      "messages": {"dm": "Hi {business_name}, TODO"}}})
        code, out, err = run("route", "--run", str(self.run_dir), "--as-of", "2026-11-22")
        self.assertEqual(code, 2)
        self.assertIn("verified_gap is empty", err)
        self.assertIn("placeholder", err)

    def test_recorded_dm_is_suppressed_next_time(self):
        self.prepare_and_fill()
        self.assertEqual(run("route", "--run", str(self.run_dir), "--as-of", "2026-11-22")[0], 0)
        ledger = Path(self.tmp.name) / "ledger.jsonl"
        code, out, err = run("record", "--ledger", str(ledger), "--run", str(self.run_dir), "--key", "example-grill.test",
                             "--channel", "instagram_dm", "--outcome", "sent", "--on", "2026-11-22")
        self.assertEqual(code, 0, err)
        code, out, err = run("route", "--run", str(self.run_dir), "--as-of", "2026-11-23", "--ledger", str(ledger))
        self.assertEqual(code, 0, err)
        routed = json.loads((self.run_dir / "routed.json").read_text(encoding="utf-8"))
        self.assertEqual({b["key"]: b["channel"] for b in routed["businesses"]}["example-grill.test"], "suppressed")

    def test_prepare_will_not_overwrite_agent_work(self):
        self.prepare_and_fill()
        code, out, err = run("prepare", "--run", str(self.run_dir))
        self.assertEqual(code, 2)
        self.assertIn("--force", err)

    def test_places_dedupe_by_domain_and_strip_branch_suffix(self):
        items = [
            {"title": "Grill (Downtown)", "website": "https://www.grill.test/", "reviewsCount": 100, "placeId": "a", "address": "1 A St"},
            {"title": "Grill", "website": "http://grill.test/", "reviewsCount": 50, "placeId": "b", "address": "2 B St"},
            {"title": "No Site Cafe", "website": None, "reviewsCount": 10, "placeId": "c", "address": "3 C St"},
        ]
        rows = orr.places_to_seed(items)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["business_name"], "Grill")
        self.assertEqual(rows[0]["review_count"], "150")

    def test_find_accepts_apify_201_created(self):
        # Apify's run-sync-get-dataset-items answers 201 with the items (2026-11-24: 90 paid places were
        # printed as an error and not saved because find only accepted 200).
        items = [{"title": "Cake Shop", "website": "https://cake.test/", "reviewsCount": 3, "placeId": "p", "address": "1 A St"}]
        old_http, old_env = orr.http_json, orr.load_env
        orr.http_json = lambda *a, **k: (201, items)
        orr.load_env = lambda: {"APIFY_API_TOKEN": "test"}
        try:
            args = type("A", (), {"run": str(self.run_dir / "new"), "query": "cakes", "location": "Testville",
                                  "max": 1, "reviews": 0, "force": False})()
            self.assertEqual(orr.cmd_find(args), 0)
        finally:
            orr.http_json, orr.load_env = old_http, old_env
        self.assertTrue((self.run_dir / "new" / "raw" / "apify_places.json").exists())
        self.assertTrue((self.run_dir / "new" / "seed.csv").exists())

    def test_hunter_low_confidence_email_is_not_used(self):
        email, _ = orr.best_email({"email": ""}, {"hunter_emails": [{"email": "x@y.test", "confidence": 40}]})
        self.assertEqual(email, "")
        email, _ = orr.best_email({"email": ""}, {"hunter_emails": [{"email": "x@y.test", "confidence": 92}]})
        self.assertEqual(email, "x@y.test")


if __name__ == "__main__":
    unittest.main()
