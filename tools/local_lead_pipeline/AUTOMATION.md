# Automation candidate mode

`automation_prospecting.py` complements the website-oriented `run_pipeline.py`.
It does **not** search the internet by itself, schedule runs, use an LLM/API, send
outreach or mark a candidate verified. The agent researches; Python handles the
repeatable state and artifacts. Workflow: `../../workflows/automation_prospecting.md`.

## Commands

Run at workspace root with Python >=3.10 (on Ali's Windows machine substitute the
absolute Python310 interpreter recorded in the workflow):

```powershell
python agency-workflows/tools/local_lead_pipeline/automation_prospecting.py queries --seed <batch.json>
python agency-workflows/tools/local_lead_pipeline/automation_prospecting.py build --seed <batch.json> --ledger <business-outcomes.jsonl> --as-of 2026-10-15 --out <fresh-build-folder>
python agency-workflows/tools/local_lead_pipeline/automation_prospecting.py check --out <fresh-build-folder>
python agency-workflows/tools/local_lead_pipeline/automation_prospecting.py record --seed <batch.json> --ledger <business-outcomes.jsonl> --candidate <slug> --outcome callback --on 2026-10-15 --followup-on 2026-10-20 --notes 'Owner requested Tuesday callback'
python -m unittest discover -s agency-workflows/tools/local_lead_pipeline -p test_automation_prospecting.py
```

The date is explicit to avoid execution-host timezone mistakes. Do not log a call
unless it happened. The ledger is shared across campaigns for the same business,
not recreated for every batch. No existing output directory is overwritten. Exit
0 means local operation succeeded; 2 means invalid input/state/path. Error text
identifies the fix. Builds are sequential; never run two writers on one ledger.

## JSON input contract (version 1)

Top level: `schema_version: 1`, `campaign`, `geography`, `owner`, `queries` (string
array), `candidates` (nonempty array). Candidate fields:

- `id` (safe lowercase slug), `business_name`, `sector`, `geography`, `website`,
  `phone` (North American number), `contact_role`, `fit_reason`.
- `delivery_scope`: `low`, `moderate`, `high` (research judgment, rationale in fit_reason).
- `research_hold` boolean, `hold_reason` if true; `verification_status` only `unverified`.
- `evidence`: objects with unique `id`, `kind`, `url`, `observed_on` (ISO date),
  `method` (`live_page`, `browser`, `search_snippet`), `observation` (paraphrase).
  Kinds: `identity`, `contact`, `workflow`, `demand`, `counterevidence`.
  Demand evidence also needs `strength: self_reported|independent`. Own-site
  testimonials cannot be classified independent. A directory without actual demand
  evidence does not qualify as a demand source.
- `identity_evidence`, `phone_evidence`, `fact_evidence`: nonempty arrays of IDs
  referencing identity/contact/workflow evidence respectively.
- `observed_fact`, `pain_hypothesis`, `validation_question`, `call_opener`,
  `disqualify_if`, `counter_evidence` (string array), `next_questions` (string array).
- `pilot`: strings `workflow`, `first_step`, `ai_role`, `deterministic_role`,
  `measure`, `prerequisites`.

No client-named fixtures live here. Focused tests include a complete synthetic row
that shows the schema. Real batches belong in commissioning-business state.

## Outputs / ranking

`candidates_ranked.json`, `CALL_QUEUE.md`, `briefs/*.md`, `manifest.json`,
`run_summary.md`. All records remain unverified and pain hypotheses stay hypotheses.
Research score 0–9: demand (3 independent page read within 30 days, 1 self-reported
or discovery-only, 0 unknown), delivery scope (3 low, 2 moderate, 0 high), workflow
page read (2), phone page read (1). It is an explicit research heuristic, not ROI.
Queue state sorts before score. Stale/snippet identity/phone/workflow sources and
explicit holds cannot enter `human_review`.

Duplicates share normalized domain or phone; the first row wins. Merge evidence
in the input if needed. The summary lists omitted IDs. Shared central switchboards
or domains can merge branches deliberately; review them rather than treating each
branch as a fresh sales target.

`record` appends JSONL events with ID/domain/phone keys. DNC is sticky even if an
event later says something else. Closed/suppressed records have no generated brief,
opener, validation question or next questions. Future callbacks are scheduled;
due callbacks re-enter human review. The full script remains review preparation,
not an auto-dialer. Rejections and booked discoveries exit the prospecting queue.

`check` validates artifacts against the source and current ledger; any ledger/seed
change invalidates old builds. Keep historical builds as history, not call lists.
Human review belongs in adjacent `review_notes.md`, not edited generated files.

## Limits / feedback

Source facts and self-reported demand still require human checking. Date records
access time, not the age of a customer review; note old reviews in observations.
The CLI cannot establish company size, budget, authority, actual traffic, private
CRM contents, phone-number classification or a legal basis to contact. It does not
parse pages to invent a business problem. Use current primary guidance before calls.
Identity suppression is best effort across changed domains/numbers; merge known
aliases in the ledger/research. There is no automatic identity-resolution service.
