# Local Lead Pipeline

To turn audited businesses into an email draft, an Instagram DM list or a phone list, use
[OUTREACH_ROUTER.md](OUTREACH_ROUTER.md) (`outreach_router.py`). It never sends.

Automation-first prospecting uses the adjacent [AUTOMATION.md](AUTOMATION.md)
tool contract and `automation_prospecting.py`. The website-audit commands below
are unchanged.

No-Google-Places MVP for Iqan prospecting.

This tool turns seed leads or Firecrawl search results into **unverified candidates**:

- ranked candidate CSV/JSON (`verification_status` is always `unverified` — only a human review can flip it)
- internal audit markdown files with a Verification Gate section
- review-only outreach drafts carrying a DO-NOT-SEND banner
- a run summary

It does not send emails or DMs, and it cannot mark a lead verified.

## Criteria (2026-07-02 redesign)

A good-fit lead = **provable demand + one specific fixable gap**. The tool assigns each candidate a `gap_type` and a `recommended_artifact` matched to it:

- `no_owned_site` -> one-page mockup + founder note (the only gap that gets a mockup)
- `not_indexable` -> short technical note (site exists but robots noindex hides it from Google)
- `possible_hidden_site` -> nothing until the probed domain is manually confirmed
- `no_order_path` / `weak_journey` -> short specific audit note
- `none_confirmed` -> no artifact, no outreach draft

`high` priority requires supplied demand evidence (rating/review count); a big gap alone caps at `medium`.

## Built-in false-positive guards

Added after two real misfires (2026-07-01: Wise Town Cafe "weak site" — actually a full site whose nav was stripped by main-content scraping; Luna Crepes "no site" — actually a real site hidden by noindex):

- **Nav-link signals**: scrapes request Firecrawl's `links` format and check link paths (`/menu`, `/order`, ...) so a stripped nav can't produce a false "no menu" claim.
- **Noindex detection**: robots meta is read from every scrape; a noindexed site is a distinct gap (`not_indexable`), not a "weak site."
- **Aggregator-mirror phrases**: pages that say "not an official website" are never treated as the business's own site, regardless of domain.
- **Canonical-domain probe**: for search-discovered candidates with no website, the tool guesses `name.ca`/`name.com`/name+category domains and probes them directly (search cannot see noindexed sites). A hit becomes `candidate_canonical_domain` for manual confirmation, never an auto-accepted fact.

These guards reduce false positives; they do not replace the manual verification pass in the workflow.

## Lead Segments

The pipeline separates score from sales angle:

- `no_owned_site` - no owned site found by search or direct probe; relies on third-party/mirror pages.
- `good_site_not_indexable` - site exists but is invisible to Google (one-line fix pitch).
- `weak_owned_site` - owned website exists but the customer journey appears weak.
- `good_site_possible_automation` - site basics look decent; consider reviews, local SEO, analytics, promos, or automation.
- `chain_or_low_fit` - likely chain/multi-location/weak fit.
- `skip` - do not contact without manual verification (includes probe hits pending confirmation).

Use `verification_status`, `gap_type`, and `outreach_confidence` before acting on any row. A high score means "verify first," never "send."

## Quick Start

From `web-clients/`:

```powershell
python .\agency-workflows\tools\local_lead_pipeline\run_pipeline.py --demo
```

From `agency-workflows/`:

```powershell
python .\tools\local_lead_pipeline\run_pipeline.py `
  --config .\tools\local_lead_pipeline\config.example.json `
  --seed-csv .\tools\local_lead_pipeline\seed_leads.example.csv `
  --out ..\.tmp\local-lead-audits\first-pass
```

## Real Lead CSV

Create a CSV with these columns:

```csv
business_name,niche,city,website,instagram,email,phone,source_url,rating,review_count,notes
```

Only `business_name` plus `website` or `source_url` is required.

Use `notes` for review flags such as:

```txt
do not contact
needs manual verification
friend/warm lead
```

Rows marked `do not contact` do not generate outreach drafts.

## Optional Firecrawl

If `FIRECRAWL_API_KEY` exists in `.env`, the tool tries Firecrawl scrape first. If Firecrawl is missing or fails, it falls back to basic HTML fetching.

Search discovery is optional:

```powershell
python .\tools\local_lead_pipeline\run_pipeline.py --config .\tools\local_lead_pipeline\config.example.json --search --limit 10
```

Review search-discovered leads carefully. Web search can return directories, articles, socials, and unrelated pages.

## Harness Verification

This tool supports the local lead audit workflow's harness standard. Before a real run, know the Instructions, Tools, Environment, State, Feedback checks, and output directory. After a run, use `run_summary.md` as the state record for the next session.

Generated summaries include the lecture 5-12 harness fields: startup/resume path, system-of-record pointers, validation layers, observability, side-effect confirmation, clean-exit status, and the manual-review gate before outreach.

The generated `run_summary.md` includes a `System Of Record` section. If a later phase creates Google Sheets, Gmail drafts, CRM records, or private landing pages, add those external links and owner/status before treating the run as recoverable.

Free smoke test after script or workflow edits:

```powershell
python .\agency-workflows\tools\local_lead_pipeline\run_pipeline.py --demo --out .\.tmp\local-lead-audits\harness-smoke-test
```

For a real run, verify the expected artifacts:

```powershell
$run = ".\.tmp\local-lead-audits\first-pass"
Test-Path "$run\leads_ranked.csv"
Test-Path "$run\leads_ranked.json"
Test-Path "$run\run_summary.md"
Test-Path "$run\audits"
Test-Path "$run\outreach"
```

If output is missing, noisy, or surprising, do not treat it as a model issue first. Map the failure to one of the harness subsystems: Instructions, Tools, Environment, State, or Feedback. Then fix the smallest layer and rerun the cheapest safe check.

## Output

Default:

```txt
web-clients/.tmp/local-lead-audits/<timestamp>/
```

Files:

```txt
leads_ranked.csv
leads_ranked.json
run_summary.md
audits/
outreach/
raw/
```

## Next Phases

1. Add Google Sheets sync.
2. Add Gmail draft creation.
3. Add private audit landing pages.
4. Add scheduled weekly runs.
5. Add structured AI audit generation once the prompt/schema is stable.
