"""Offline tests for opportunity_scan.py and its router hooks (synthetic businesses, fake fetcher, no network)."""
import argparse
import csv
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import opportunity_scan as osc  # noqa: E402
import outreach_router as orr  # noqa: E402

AS_OF = dt.date(2026, 11, 24)

CLINIC_HOME = """<html><head><title>Sample Physio</title></head><body>
<a href="/contact">Contact</a><a href="/services">Services</a><a href="/old-page">Old page</a>
<a href="/forms/new-patient-intake.pdf">New patient intake form</a>
<p>Call us to book your first assessment.</p><p>Phone 613-555-0100</p>
<footer>&copy; 2021 Sample Physio</footer></body></html>"""
CLINIC_CONTACT = "<html><body><form><input type=email><textarea></textarea></form></body></html>"

SALON_HOME = """<html><head><meta name="viewport" content="width=device-width"><title>Demo Salon</title></head><body>
<a href="https://www.fresha.com/book-now/demo-salon">Book now</a><a href="/faq">FAQ</a><a href="tel:+16135550199">Call</a>
<script src="https://embed.tawk.to/abc/default"></script><footer>© 2026</footer></body></html>"""

PAGES = {
    "https://physio.test": {"status": 200, "final_url": "http://physio.test/", "body": CLINIC_HOME, "content_type": "text/html"},
    "http://physio.test/contact": {"status": 200, "final_url": "http://physio.test/contact", "body": CLINIC_CONTACT, "content_type": "text/html"},
    "http://physio.test/services": {"status": 200, "final_url": "http://physio.test/services", "body": "<p>Massage</p>", "content_type": "text/html"},
    "http://physio.test/old-page": {"status": 404, "final_url": "http://physio.test/old-page", "body": ""},
    "https://salon.test": {"status": 200, "final_url": "https://salon.test/", "body": SALON_HOME, "content_type": "text/html"},
    "https://salon.test/faq": {"status": 200, "final_url": "https://salon.test/faq", "body": "<p>Questions</p>", "content_type": "text/html"},
}


def fake_fetch(url, method="GET", timeout=20):
    hit = PAGES.get(url.rstrip("/")) or PAGES.get(url)
    if not hit:
        return {"status": None, "final_url": url, "body": "", "error": "unknown host"}
    return {**hit, "body": hit["body"] if method == "GET" else ""}


def review(stars, text, replied=False):
    return {"stars": stars, "text": text, "publishedAtDate": "2026-11-01T00:00:00Z", "reviewUrl": "https://maps.test/r",
            "responseFromOwnerText": "Thanks!" if replied else None}


PLACES = [
    {"title": "Sample Physio", "website": "https://physio.test", "placeId": "p1", "bookingLinks": [],
     "openingHours": [{"day": d, "hours": "9 AM to 5 PM"} for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")]
     + [{"day": "Saturday", "hours": "Closed"}, {"day": "Sunday", "hours": "Closed"}],
     "reviews": [review(2, "Nobody answers the phone, I called five times."),
                 review(3, "Great care but I went straight to voicemail twice."),
                 review(5, "They always answer the phone quickly and kindly.")]
     + [review(5, f"Great visit number {i}") for i in range(8)]},
    {"title": "Demo Salon", "website": "https://salon.test", "placeId": "s1", "bookingLinks": [{"url": "https://fresha.com/x"}],
     "openingHours": [{"day": "Monday", "hours": "10 AM to 8 PM"}],
     "reviews": [review(5, f"Lovely cut {i}", replied=True) for i in range(9)]},
    {"title": "No Site Nails", "website": "", "placeId": "n1", "reviews": []},
]
SEED = [
    {"business_name": "Sample Physio", "website": "https://physio.test", "phone": "613-555-0100", "niche": "Physiotherapist"},
    {"business_name": "Demo Salon", "website": "https://salon.test", "phone": "613-555-0199", "niche": "Hair salon"},
    {"business_name": "No Site Nails", "website": "", "phone": "613-555-0111", "niche": "Nail salon", "place_id": "n1"},
]


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run = Path(self.tmp.name)
        (self.run / "raw").mkdir()
        (self.run / "raw" / "apify_places.json").write_text(json.dumps(PLACES), encoding="utf-8")
        (self.run / "raw" / "enrichment.json").write_text(json.dumps([{"key": "physio.test", "pagespeed_mobile": 31, "largest_paint": "8.1 s"}]), encoding="utf-8")
        with (self.run / "seed.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=orr.SEED_FIELDS, extrasaction="ignore")
            w.writeheader()
            w.writerows(SEED)
        args = argparse.Namespace(run=str(self.run), as_of="2026-11-24", max_pages=6, no_fetch=False, force=False)
        self.assertEqual(osc.cmd_scan(args, fetcher=fake_fetch), 0)
        data = json.loads((self.run / "raw" / "opportunities.json").read_text(encoding="utf-8"))
        self.by = {b["business_name"]: b for b in data["businesses"]}

    def tearDown(self):
        self.tmp.cleanup()

    def ids(self, name):
        return {o["id"]: o for o in self.by[name]["opportunities"]}

    def test_clinic_findings_are_specific_and_labelled(self):
        o = self.ids("Sample Physio")
        self.assertEqual(o["review_phone_unreachable"]["confidence"], "observed")
        self.assertEqual(len(o["review_phone_unreachable"]["evidence"]), 2, "the positive 'always answer' review must not match")
        self.assertEqual(o["no_online_booking"]["confidence"], "hypothesis")
        self.assertTrue(o["no_online_booking"]["needs_browser_check"])
        for fid in ("call_to_book", "pdf_intake_forms", "broken_links", "no_https", "no_mobile_viewport",
                    "stale_copyright", "slow_mobile", "after_hours_gap", "unanswered_reviews", "unanswered_negative_reviews"):
            self.assertIn(fid, o, fid)
        self.assertIn("404", o["broken_links"]["evidence"][0])
        self.assertEqual(self.by["Sample Physio"]["top"], "review_phone_unreachable")

    def test_salon_with_booking_and_chat_gets_counter_evidence_not_pitches(self):
        o = self.ids("Demo Salon")
        for fid in ("no_online_booking", "call_to_book", "after_hours_gap", "no_chat_or_faq", "unanswered_reviews",
                    "no_https", "no_mobile_viewport", "no_click_to_call", "stale_copyright"):
            self.assertNotIn(fid, o, fid)
        ce = " ".join(self.by["Demo Salon"]["counter_evidence"])
        self.assertIn("Fresha", ce)
        self.assertIn("Tawk.to", ce)
        self.assertIn("replies to most reviews", ce)

    def test_no_website_makes_no_site_claims_without_demand(self):
        self.assertEqual(self.by["No Site Nails"]["opportunities"], [])
        f, _ = osc.build_findings({"fetch_error": "no website"}, osc.review_signals([], AS_OF), {"known": False}, False, {}, 182)
        self.assertEqual([(x["id"], x["confidence"]) for x in f], [("no_website_on_google", "hypothesis")])
        f, _ = osc.build_findings({"fetch_error": "homepage returned 409 with no HTML"}, osc.review_signals([], AS_OF), {"known": False}, False, {}, 99)
        self.assertEqual(f[0]["id"], "site_down")
        self.assertIn("No opportunity found", (self.run / "OPPORTUNITIES.md").read_text(encoding="utf-8"))

    def test_no_fetch_rerun_uses_cache(self):
        def boom(*a, **k):
            raise AssertionError("network used")
        args = argparse.Namespace(run=str(self.run), as_of="2026-11-24", max_pages=6, no_fetch=True, force=False)
        self.assertEqual(osc.cmd_scan(args, fetcher=boom), 0)
        data = json.loads((self.run / "raw" / "opportunities.json").read_text(encoding="utf-8"))
        self.assertEqual({b["business_name"]: b["top"] for b in data["businesses"]}["Sample Physio"], "review_phone_unreachable")

    def test_prepare_merges_and_route_enforces_choice_and_tone(self):
        self.assertEqual(orr.main(["prepare", "--run", str(self.run)]), 0)
        review_path = self.run / "review.json"
        rv = json.loads(review_path.read_text(encoding="utf-8"))
        physio = next(b for b in rv["businesses"] if b["key"] == "physio.test")
        self.assertIn("review_phone_unreachable", {o["id"] for o in physio["facts"]["opportunities"]})
        for b in rv["businesses"]:
            b["verdict"] = "skip"
        physio.update({"verdict": "pitch", "verified_gap": "Two recent reviews say calls go unanswered", "evidence": ["reviews"],
                       "chosen_opportunity": "made_up_id"})
        physio["messages"]["call_opener"] = "Hi, you're losing patients because nobody answers. Want an AI receptionist?"
        review_path.write_text(json.dumps(rv), encoding="utf-8")
        self.assertEqual(orr.main(["route", "--run", str(self.run), "--as-of", "2026-11-24"]), 2)
        physio["chosen_opportunity"] = "review_phone_unreachable"
        physio["messages"]["call_opener"] = "Hi, two recent reviews mention calls going to voicemail. How do you handle calls while everyone is with a patient?"
        review_path.write_text(json.dumps(rv), encoding="utf-8")
        self.assertEqual(orr.main(["route", "--run", str(self.run), "--as-of", "2026-11-24"]), 0)


class ParserTests(unittest.TestCase):
    def test_hours(self):
        h = osc.hours_signals([{"day": "Monday", "hours": "9 AM to 6 PM"}, {"day": "Sunday", "hours": "Closed"},
                               {"day": "Tuesday", "hours": "10 AM to 8 PM"}])
        self.assertEqual(h["closed_days"], ["Sunday"])
        self.assertEqual(h["closes_by_6pm"], ["Monday"])

    def test_new_themes_and_sensitive_reviews(self):
        rev = osc.review_signals([
            review(1, "Arrived for my 4pm and they were closed. A simple phone call beforehand would have helped."),
            review(3, "Fine cut but a different price than the one on their website."),
            review(1, "The owner made racist comments to me.")], AS_OF)
        self.assertIn("review_no_notice", rev["themes"])
        self.assertIn("review_outdated_site_info", rev["themes"])
        self.assertTrue(rev["sensitive"])
        findings, counter = osc.build_findings({"fetched": False}, rev, {"known": False}, False, {})
        ids = {f["id"] for f in findings}
        self.assertNotIn("unanswered_negative_reviews", ids)
        self.assertIn("conduct concerns", " ".join(counter))

    def test_brochure_pdf_and_cloudflare_links_are_not_findings(self):
        page = osc.parse_page("https://x.test/", '<a href="/docs/Mental-Performance-Brochure.pdf">Brochure</a>'
                              '<a href="/forms/consent-form.pdf">Consent</a><a href="/cdn-cgi/l/email-protection#ab">[email]</a>')
        sig = osc.site_signals({"pages": [page]}, "", AS_OF)
        self.assertEqual(sig["pdf_forms"], ["https://x.test/forms/consent-form.pdf"])
        res = osc.scan_site("https://x.test", 2, fetcher=lambda u, m="GET", timeout=20: (
            {"status": 200, "final_url": "https://x.test/", "body": '<a href="/cdn-cgi/l/email-protection#ab">e</a>'}
            if u.rstrip("/") == "https://x.test" else {"status": 404, "final_url": u, "body": ""}))
        self.assertEqual(res["broken_links"], [])

    def test_admin_pain_signals_from_site(self):
        page = osc.parse_page("https://supply.test/", (
            '<p>Phone 613-555-0100 Fax: 613-555-0101</p><p>Email your orders to orders@supply.test</p>'
            '<a href="/docs/Credit-Application.pdf">Credit application</a><a href="/docs/catalog.pdf">Catalog</a>'
            '<a href="/forms/new-patient.pdf">New patient form</a>'
            '<a href="/contact">Request a quote</a><form><input type=email><textarea></textarea></form>'))
        sig = osc.site_signals({"pages": [page]}, "613-555-0100", AS_OF)
        self.assertEqual(sig["admin_pdfs"], ["https://supply.test/docs/Credit-Application.pdf"])
        self.assertIn("613-555-0101", sig["fax"])
        self.assertTrue(sig["email_orders"])
        self.assertTrue(sig["quote_words"])
        rev = osc.review_signals([], AS_OF)
        ids = {f["id"] for f in osc.build_findings(sig, rev, {"known": False}, False, {})[0]}
        self.assertTrue({"pdf_business_forms", "email_orders", "fax_listed", "quote_request_form"} <= ids)

    def test_quote_and_billing_review_themes(self):
        rev = osc.review_signals([
            review(1, "They came out to look at the roof and I never received a quote. Called twice."),
            review(2, "Still waiting on the estimate three weeks later."),
            review(2, "Got billed twice for the same repair and the invoice was wrong."),
            review(5, "Sent the quote the same day and the invoice was clear.")], AS_OF)
        self.assertEqual(len(rev["themes"]["review_quote_followup"]), 2)
        self.assertEqual(len(rev["themes"]["review_billing_mixup"]), 1)

    def test_slow_estimate_and_reschedule_reviews(self):
        rev = osc.review_signals([
            review(1, "This company literally took 3 1/2 months to provide me with a basic furnace/ac annual maintenance estimate."),
            review(1, "Since then: repeated reschedules, near-zero proactive communication."),
            review(1, "Made me wait all afternoon. Never showed up. No attempt at a phone call either."),
            review(5, "They showed up on time and the estimate came the same day.")], AS_OF)
        self.assertEqual(len(rev["themes"]["review_quote_followup"]), 1)
        self.assertEqual(len(rev["themes"]["review_no_notice"]), 2)

    def test_review_themes_ignore_praise(self):
        rev = osc.review_signals([review(5, "Front desk always picks up and called me back within the hour")], AS_OF)
        self.assertEqual(rev["themes"], {})


if __name__ == "__main__":
    unittest.main()
