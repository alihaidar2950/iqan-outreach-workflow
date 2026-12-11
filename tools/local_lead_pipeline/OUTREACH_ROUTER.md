# Outreach router

`outreach_router.py` turns Google Maps businesses into one channel each: an **email draft**,
a line on the **Instagram DM list**, a **phone list** entry, or **skip**. It sends nothing.
Workflow (who does what, the agent's verification step): `../../workflows/outreach_router.md`.

## Hard limits (top on purpose)

- **Never sends.** Email drafts are review artifacts (`CONSTRAINTS.md`: do not auto-send outreach).
  DMs are sent by a person from `dm_list.html`. Instagram's messaging API can only reply to someone
  who wrote first, and bulk DM tools get accounts banned. Do not add a DM bot.
- **No pitch without a verified gap.** `route` exits 2 if a `pitch` lacks `verified_gap`,
  `evidence`, or a clean message for its channel. The pipeline's gap is a hypothesis; the agent
  confirms it on the live page (the verifier is not the generator).
- **Apify is paid** (about $0.006 per place with contacts). `find` refuses to overwrite
  `raw/apify_places.json` without `--force`.

## Keys

In `<web-clients>/.env` only: `APIFY_API_TOKEN` (find), `PAGESPEED_API_KEY` (enrich),
`HUNTER_API_KEY` (enrich, optional; free tier is 50 searches/month). Firecrawl is used by
`run_pipeline.py`, not here.

## Commands

From `web-clients/` with the Python310 interpreter:

```powershell
$py = "$env:LOCALAPPDATA\Programs\Python\Python310\python.exe"
$t  = ".\agency-workflows\tools\local_lead_pipeline"
& $py "$t\outreach_router.py" find    --run <run> --query "lebanese restaurant" --location "Ottawa, Ontario, Canada" --max 20
& $py "$t\run_pipeline.py" --config "$t\config.example.json" --seed-csv <run>\seed.csv --out <run>\audit
& $py "$t\outreach_router.py" enrich  --run <run>
& $py "$t\opportunity_scan.py" scan   --run <run> --as-of 2026-11-24      # AI gaps, missing features, defects
& $py "$t\outreach_router.py" prepare --run <run>
#   agent fills review.json (verdict, verified_gap, evidence, messages)
& $py "$t\outreach_router.py" route   --run <run> --as-of 2026-11-22 --ledger <ledger.jsonl>
& $py "$t\outreach_router.py" record  --ledger <ledger.jsonl> --run <run> --key <key> --channel instagram_dm --outcome sent --on 2026-11-22
& $py -m unittest discover -s $t -p test_outreach_router.py
& $py -m unittest discover -s $t -p test_opportunity_scan.py
```

Exit 0 ok, 2 bad input or state (the message names the fix), 3 remote API failure.

## Files in a run folder

| File | Written by | Meaning |
|---|---|---|
| `raw/apify_places.json`, `seed.csv` | `find` | Places, de-duplicated by website domain (branches merge) |
| `audit/` | `run_pipeline.py` | Gap type per business (`no_order_path`, `weak_journey`, ...) |
| `raw/enrichment.json` | `enrich` | PageSpeed mobile score, Hunter emails (used only at confidence >= 80) |
| `raw/opportunities.json`, `OPPORTUNITIES.md`, `raw/site_scan.json` | `opportunity_scan.py scan` | Findings per business (`observed` / `hypothesis`), offer and question for each, counter-evidence; `prepare` merges them into `facts.opportunities` |
| `review.json` | `prepare`, then the agent | Facts + contact per business; agent sets `verdict` and messages |
| `routed.json`, `ROUTE_SUMMARY.md` | `route` | Channel per business |
| `DM_LIST.md`, `dm_list.html` | `route` | Phone-friendly cards: Copy, Open DM (`ig.me/m/<handle>`), Profile |
| `EMAIL_DRAFTS.md`, `PHONE_LIST.md` | `route` | Drafts and call openers |

## Routing

`skip` verdict → skip. Any contact key (domain, `ig:`, `tel:`, `email:`) already in the ledger →
`suppressed`, so nobody is messaged twice. `record --channel contact_form` logs a pitch a person sent through the business's own website form (forms with reCAPTCHA are never submitted by an agent). Otherwise: email if one is published or Hunter-confident,
else Instagram DM if a handle exists, else phone, else `unreachable`.

Learned 2026-11-22 (5-restaurant test): only 2 of 4 restaurants publish an email, and the best gap
had none, which is why the DM list exists. Searching ~20–30 places yields about 5 pitchable leads.

## Opportunity scan

`opportunity_scan.py` reads the Google profile Apify returned (reviews with owner replies, hours,
booking links) and fetches the homepage plus up to 6 telling pages (contact, booking, services,
pricing, FAQ, forms) with plain HTTP. It checks up to 25 internal links for 404/5xx; 401/403/429
count as bot walls, not broken pages. Findings and their offers live in `CATALOG` in the tool.

- Review complaints are matched as complaint phrases ("nobody answers", "straight to voicemail",
  "never heard back", "double-booked"), so praise like "always answers the phone" does not match.
  Evidence keeps a short quote, stars and date; reviewer names are never pulled.
- Absence findings (`no_online_booking`, `no_chat_or_faq`, `after_hours_gap`, `no_click_to_call`)
  are `hypothesis`: JavaScript widgets don't appear in raw HTML. Confirm in a browser or drop.
- **Admin-pain signals (2026-11-29, for the "remove one weekly admin chore" offer):** `fax_listed`,
  `email_orders` ("email your orders to"), `pdf_business_forms` (order, quote, credit or account PDFs),
  `quote_request_form`, and review themes `review_quote_followup` (a quote or estimate never came) and
  `review_billing_mixup`. They show paper- or quote-heavy work, not a defect: the email asks how that
  work is handled today and offers a free 30-minute admin audit. Search trades, distributors and
  professional offices for them (`--query "hvac contractor"`, `"wholesale distributor"`, ...).
- `route` refuses a `chosen_opportunity` that the scan did not produce, and any message that
  diagnoses or promises (`OVERCLAIM`: "you're losing", "costing you", "guarantee", "30% more").
