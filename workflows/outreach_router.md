# Outreach router workflow

Find local businesses, confirm one specific gap on each, and hand every pitchable one to a single
channel: email draft, Instagram DM list, or phone list. Tool contract and commands:
`tools/local_lead_pipeline/OUTREACH_ROUTER.md`.

The gap is not only the website. The opportunity scan (step 4b) also looks for an **AI gap** (calls
or messages going unanswered in reviews, unanswered reviews, no booking after hours), a **missing
feature** (no online booking, "call to book", PDF intake forms) or a **site defect** (broken links,
no https, not mobile-ready, slow). Each finding carries the offer and the question to ask.

## IQAN outreach reset (2026-11-30): read this first

Ali locked a new approach after 27 cold emails got no replies and he judged them spam-like
(`web-clients/clients/iqan/DECISIONS.md` 2026-11-30, `strategy/outreach-reset-20261130/PLAYBOOK.md`).
For IQAN's own outreach this workflow is now **research, not pitch-writing**:

- Use the pipeline to find businesses and check facts. Do not turn its findings into batch emails.
- Order of channels: Ali's network and referrals, then Saturday walk-ins in Ottawa with something
  made for each business, then **at most 10 personal emails a day** where a visit isn't possible
  (Ali raised it from 5 a week on 2026-12-03).
- Every email: researched owner (name, story, one real thing), Ali writes or rewrites the first line,
  offers something already made and asks permission to send it, no link in email 1.
- **Banned openers:** PageSpeed scores, review counts, "I noticed your website", the same template
  with numbers swapped, info@ when a name can be found.
- The rules below (approval before sending, claim only what was seen, CASL, the ledger) still apply.

**Updated 2026-12-03 (Ali: "from now on, this is how I expect you to write or draft emails").** First
emails to local businesses follow `templates/outreach/personal_email.md`: their own story, who Ali is,
one problem, and a sample as a picture in the body. This replaces "no images in the first email" below.
The research goes wider than websites: name each business's clearest problem and the fix IQAN can build.

## Higher-paying track (Ali, 2026-12-03)

Ali: "expand our outreach workflow to include higher paying SMBs as well". This runs **beside** the
local track above, with the same approval, channel order and limit: 10 personal emails a day in total.

**Who qualifies:** about 5–50 people, trading for years, no software team, a named owner or manager,
and paperwork someone is paid to do by hand. Good fits: builders and property managers, trades,
distributors, sign and print shops, accounting and other professional offices.
**Skip** government, schools, chains, staffing agencies, large groups, and tech companies that can
hire their own engineers.

**Evidence = their job ads.** Back-office work rarely shows on a website; an ad for a clerk or scheduler
lists it and shows there is a budget. It does not prove the work is a problem, so the email asks.

1. `tools/local_lead_pipeline/hiring_signals.py search --city-id 22409 --out <run>/raw/hiring.json`
   (Ottawa, free). It marks weak signals: about $36–38.50/hour with generic tasks often means an
   immigration-related ad.
2. Read the ad (`read --id`), then the company's site in a browser. Keep it only if you can name the
   task, the person to write to, and one fix.
3. Check both the ledger and `do_not_contact`. Save the batch as `LEADS.md` in the run folder.
4. Write with `templates/outreach/personal_email.md`. The sample picture shows **their task** done
   automatically, on made-up data.

**Offer:** one task, one fixed price, staff approve the result. No price in the first email; Ali sets it
(not set for this track yet, so ask him before quoting).

**Never:** write to an address published only for job applications, suggest replacing the person they
are hiring, or claim their work is slow or wrong.

## Hard rules

- Nothing is sent without Ali's approval of that exact batch. DMs are sent by Ali from
  `dm_list.html`. Email: since 2026-11-25 the agent may send through the Gmail connector (signed in
  as ali@iqan.io) once Ali has seen the final emails and said yes in chat; see **Sending** below and
  `CONSTRAINTS.md` (Verification Rules). Tools never send.
- A message may only claim what the agent saw on the live page or in the run's data. Two false
  pitches in 2026-07 (a "weak site" that was a full site, a "no site" that was noindexed) are why.
- Apify is paid. Reuse `raw/apify_places.json`; pull again only when Ali asks for a new batch.
- A message cites one observed fact, then **asks** the finding's question. It never diagnoses
  ("you're losing patients"), never promises results, and never claims an absence the agent did
  not confirm in a real browser. `route` rejects overclaims. No fake inquiries or test bookings to
  "prove" a slow reply: that is deceptive and wastes the business's time.

- **Concept sites for a pitch** are built the default way: a cinematic scroll-film site
  (`frontend_design.md`, "Default build"; Ali, 2026-11-24), never a plain static page. Film tools:
  `tools/scroll_film/film_chain.py`, `film_master.py`, `film_sheet.sh`.

## Steps

1. **Run folder.** Client state lives in `web-clients/clients/<business>/prospecting/<campaign>-<date>/`;
   the shared ledger is `clients/<business>/prospecting/outreach-ledger.jsonl`.
2. **Find.** `outreach_router.py find` with one niche and one location (`--query` repeats). Ask for
   20–30 places to get ~5 leads. For the opportunity scan pull `--reviews 30`: reply rate and
   complaint themes need more than 10 reviews.
3. **Audit** (food businesses). `run_pipeline.py --seed-csv <run>/seed.csv --out <run>/audit`. Its
   gap checks are tuned for menus and ordering; skip it for clinics, salons and services.
4. **Enrich.** `outreach_router.py enrich` (PageSpeed mobile, Hunter for missing emails).
4b. **Scan.** `opportunity_scan.py scan --run <run> --as-of <date>` writes `OPPORTUNITIES.md` and
   `raw/opportunities.json` (plain HTTP, free). `observed` findings were seen directly;
   `hypothesis` findings are absences in raw HTML and need a browser check before use.
   **AI-answers scan** (service businesses that customers find by asking Google: trades,
   clinics, lawyers, dentists): `skills/search-skill/` reads Google's AI answer for that
   business's customer questions and lists who it names instead. Read its README first and run
   it through `tools/search_skill.py`. For a prospect, keep it small (5 to 8 questions, work
   folder `clients/iqan/prospecting/search/<business>-<date>/`); a paid read needs Ali's yes.
   A finding like "Google's AI names two rivals and not you for *emergency plumber Kanata*" is
   the thing made for that business under the 2026-11-30 reset: show it on a walk-in or as the
   picture in a personal email. It is not an opener with a number, and never a promise that
   Google will name them. For a client, the full twelve-check run is a deliverable.
5. **Prepare.** `outreach_router.py prepare` writes `review.json`.
6. **Verify and write (agent).** For each business, open the live site in a real browser and read
   the Google profile fields in `review.json`. Reject any gap you cannot see yourself. Set
   `verdict` (`pitch`/`skip`), `verified_gap` (one sentence), `evidence`, `chosen_opportunity`
   (one id from `facts.opportunities`, the strongest one you confirmed), and the message for the
   channel it will use. Read `counter_evidence` first: a business that already books online and
   answers its reviews is not pitched an AI receptionist on a hunch.
   - **DM**: under ~120 words, first person as Ali, one compliment from real data (reviews,
     locations), one gap, one offer (free preview), one question. No links.
   - **Email**: short subject, same shape; mailing address and unsubscribe line are added at send time.
   - **Call opener**: two sentences and a question.
   - **Copy rules**: read `skills/cold-email/SKILL.md` (vendored 2026-11-29, IQAN override on top):
     open on their world, a short lowercase subject, one ask, no links or images in the first
     email, plain text, every extra observation verified. Who we are goes in the signature.
   - **Opportunity email shape** (clinics, salons, services): what we saw (one fact, quoted or
     linked) → the finding's question → what we would set up, in one line → offer a free demo built
     on their own content (for example an AI receptionist answering from their FAQ, or their intake
     form as an online form). Defects go in as a free tip with no hard pitch.
7. **Route.** `outreach_router.py route --ledger <ledger>`. Exit 2 lists exactly what to fix.
8. **Hand off.** Send Ali `dm_list.html` (SendUserFile reaches his phone). Max 10–15 DMs a day.
9. **Record.** When Ali says which went out, `record ... --outcome sent`. Replies and bookings are
   recorded the same way; `do_not_contact` is permanent.

## Done when

`route` exits 0, every `pitch` has evidence, the DM list is delivered, and the run folder holds a
short `RESULTS.md` (counts per channel, cost, lessons). Nothing sent by the system.

## Concept-site pitch by email (learned 2026-11-24/25, six Ottawa leads)

**Lead selection.** Businesses with no site of their own rarely publish an email (of 87 Ottawa
bakeries, caterers and Middle Eastern restaurants, 1 had both). Look instead for a published email
plus a free-builder page (`*.wixsite.com`, `*.chatgpt.site`, GoDaddy builder with its promo bar,
Canva/Square pages) or an own site with a visible gap: PDF-only menus, no order/quote path, a
30-second mobile load. Strong no-email businesses go to the phone list. Run PageSpeed calls into
separate files: parallel runs writing one temp file swapped results between sites.

**Pitch email (template: `templates/outreach/concept_pitch_email.md`).** v2.1, Ali's revisions:
open on the gift ("I built <business> a website"), say how to view it ("Open it on your phone and
scroll slowly from the top. It opens with a short film"), never describe the film (it spoils it),
one line on what's below it for them, one checked "Why I made it", the line "It's a concept, so
nothing is fixed… we can change anything you like, however you like", then the 15-minute Calendly
walkthrough (`https://calendly.com/ali-iqan/website-walkthrough-15-min`, weekdays 5–9 pm, weekends
9–5 Eastern). **No price** (recommended 2026-11-25; Ali's published price is still unsettled).
Subjects may intrigue but never mislead (CASL).

## Sending

1. Ali reads the final emails and approves the batch in chat. Nothing else counts as approval.
2. Check every recipient against the ledger (`grep` the key or email); skip any match.
3. Send from ali@iqan.io with the Gmail connector's `send_message`: `htmlBody` plus a plain `body`.
   The connector strips remote images, so the IQAN signature banner goes in as an **inline
   attachment** (`cid:att0`, a 400 px PNG shown at 200 px, ~50 KB). Footer = Ali's Gmail signature
   (name, title, ali@iqan.io, iqan.io, mailing address) + the opt-out line ("reply 'no thanks'").
   The mailing address lives in Ali's Gmail signature; do not copy it into repo files.
   Send a test to ali@iqan.io first whenever the template or signature changed.
4. `outreach_router.py record --channel email --outcome sent` for each, with the Gmail message id.
5. Search the inbox for bounces (`mailer-daemon`, "Address not found"). Replies and bookings are
   recorded the same way; a "no thanks" is `do_not_contact`, permanent.
6. Follow-up: one short email after ~5 days, then a phone call or walk-in. Each is its own approval.
