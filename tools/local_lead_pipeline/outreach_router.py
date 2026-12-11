"""Outreach router: Google Maps leads -> verified gap -> email draft, Instagram DM list or phone list.

Commands (run from web-clients/, Python 3.10):
    find    --run DIR --query "lebanese restaurant" [--query "..."] --location "Ottawa, Ontario, Canada" --max 5
    enrich  --run DIR
    prepare --run DIR
    route   --run DIR --as-of YYYY-MM-DD [--ledger PATH]
    record  --ledger PATH --key KEY --channel instagram_dm --outcome sent --on YYYY-MM-DD [--notes TEXT]

Pipeline per run folder (see ../../workflows/outreach_router.md):
    find     Apify Google Maps Scraper -> raw/apify_places.json, seed.csv           (paid, ~$0.006/place)
    (audit)  run_pipeline.py --seed-csv seed.csv --out audit                        (existing gap checks)
    enrich   PageSpeed mobile + Hunter domain search -> raw/enrichment.json          (free tiers)
    (scan)   opportunity_scan.py scan: AI gaps, missing features, defects -> raw/opportunities.json (local)
    prepare  review.json skeleton with every fact the agent needs                   (local)
    (agent)  verifies each gap against the live page, fills verdict + messages      (Claude)
    route    DM_LIST.md, dm_list.html, EMAIL_DRAFTS.md, PHONE_LIST.md, routed.json   (local)

Nothing here sends anything. Email drafts are review artifacts; DMs are sent by a person from
the dm_list.html cards (Instagram's API cannot open a conversation, and bulk DM bots get
accounts banned). Keys come only from <web-clients>/.env: APIFY_API_TOKEN, HUNTER_API_KEY,
PAGESPEED_API_KEY. Exit 0 = ok, 2 = bad input/state (message says what to fix), 3 = remote API failure.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

WEB_CLIENTS = Path(__file__).resolve().parents[3] if (Path(__file__).resolve().parents[3] / ".env").exists() else None
ENV_FALLBACK = Path.cwd() / ".env"  # put your keys in a .env in the folder you run from

DM_MAX = 900
EMAIL_SUBJECT_MAX = 80
EMAIL_BODY_MAX = 1200
HUNTER_MIN_CONFIDENCE = 80
PLACEHOLDER = re.compile(r"\{|\}|\[[A-Z _]+\]|TODO|TBD|lorem", re.I)
# Messages ask about a pain; they never diagnose one or promise results (two false pitches in 2026-07).
OVERCLAIM = re.compile(r"\b(?:you(?:['’]re| are) (?:losing|missing out on|leaving money)|(?:is|are) costing you|"
                       r"guarantee[ds]?|\d+\s?% (?:more|increase|growth)|double your|10x)", re.I)
VERDICTS = {"pitch", "skip"}


class InputError(Exception):
    """Bad input or state; message tells the agent what to fix."""


# ---------------------------------------------------------------- helpers

def load_env() -> dict[str, str]:
    path = (WEB_CLIENTS / ".env") if WEB_CLIENTS else ENV_FALLBACK
    if not path.exists():
        raise InputError(f".env not found at {path}. Keys live only in <web-clients>/.env (see .env.example).")
    env = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip("\"'")
    return env


def need_key(env: dict[str, str], name: str) -> str:
    if not env.get(name):
        raise InputError(f"{name} is empty in .env. Add it (see tools/local_lead_pipeline/OUTREACH_ROUTER.md, Keys).")
    return env[name]


def http_json(url: str, *, data: dict | None = None, headers: dict | None = None, timeout: int = 120):
    body = json.dumps(data).encode("utf-8") if data is not None else None
    hdrs = {"User-Agent": "iqan-outreach-router", **({"Content-Type": "application/json"} if body else {}), **(headers or {})}
    req = urllib.request.Request(url, data=body, headers=hdrs, method="POST" if body else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:500]
    except (urllib.error.URLError, TimeoutError) as e:
        return None, str(e)


def domain_of(url: str) -> str:
    if not url:
        return ""
    netloc = urllib.parse.urlparse(url if "://" in url else "http://" + url).netloc.lower()
    return netloc[4:] if netloc.startswith("www.") else netloc


def ig_handle(url: str) -> str:
    if not url:
        return ""
    m = re.search(r"instagram\.com/([A-Za-z0-9._]+)", url)
    return m.group(1).rstrip(".") if m else ""


def digits(phone: str) -> str:
    d = re.sub(r"\D", "", phone or "")
    return d[-10:] if len(d) >= 10 else d


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:60] or "business"


def read_json(path: Path, what: str):
    if not path.exists():
        raise InputError(f"Missing {path}. {what}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise InputError(f"{path} is not valid JSON ({e}). Fix the file and rerun.") from e


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_seed(run: Path) -> list[dict]:
    path = run / "seed.csv"
    if not path.exists():
        raise InputError(f"Missing {path}. Run `find` first (or write seed.csv in the run_pipeline format).")
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def business_key(row: dict) -> str:
    dom = domain_of(row.get("website", ""))
    if dom:
        return dom
    if row.get("place_id"):
        return "place:" + row["place_id"]
    return "name:" + slug(row.get("business_name", ""))


def enrichment_key(rec: dict) -> str:
    """Older enrichment files have no key; derive it the same way business_key does."""
    return rec.get("key") or domain_of(rec.get("website", "")) or "name:" + slug(rec.get("business_name", ""))


# ---------------------------------------------------------------- find

def places_to_seed(items: list[dict]) -> list[dict]:
    """De-duplicate Apify places by website domain (multi-location brands become one row)."""
    rows: dict[str, dict] = {}
    for it in items:
        site = it.get("website") or ""
        key = domain_of(site) or "place:" + (it.get("placeId") or slug(it.get("title", "")))
        if key in rows:
            r = rows[key]
            r["review_count"] = str(int(r["review_count"] or 0) + int(it.get("reviewsCount") or 0))
            r["notes"] += f" Also location: {it.get('address')} ({it.get('reviewsCount')} reviews)."
            continue
        rows[key] = {
            "business_name": re.sub(r"\s*\([^)]*\)\s*$", "", it.get("title") or "").strip(),
            "niche": it.get("categoryName") or "",
            "city": it.get("city") or "",
            "website": site,
            "instagram": (it.get("instagrams") or [""])[0],
            "email": (it.get("emails") or [""])[0],
            "phone": it.get("phone") or "",
            "source_url": it.get("url") or "",
            "rating": it.get("totalScore") or "",
            "review_count": it.get("reviewsCount") or "",
            "notes": f"Address: {it.get('address')}. Categories: {'/'.join(it.get('categories') or [])}.",
            "place_id": it.get("placeId") or "",
            "google_order_or_booking": "yes" if (it.get("reserveTableUrl") or it.get("googleFoodUrl") or it.get("tableReservationLinks") or it.get("bookingLinks")) else "no",
            "google_menu_url": it.get("menu") or "",
        }
    return list(rows.values())


SEED_FIELDS = ["business_name", "niche", "city", "website", "instagram", "email", "phone", "source_url",
               "rating", "review_count", "notes", "place_id", "google_order_or_booking", "google_menu_url"]


def write_seed(run: Path, rows: list[dict]) -> None:
    with (run / "seed.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SEED_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def cmd_find(a) -> int:
    run = Path(a.run)
    raw = run / "raw" / "apify_places.json"
    if raw.exists() and not a.force:
        raise InputError(f"{raw} already exists. Apify is paid: reuse it, or pass --force to pull again.")
    tok = need_key(load_env(), "APIFY_API_TOKEN")
    payload = {
        "searchStringsArray": a.query, "locationQuery": a.location, "maxCrawledPlacesPerSearch": a.max,
        "language": "en", "skipClosedPlaces": True, "scrapeContacts": True,
        "maxReviews": a.reviews, "reviewsSort": "newest", "scrapeReviewsPersonalData": False,
        "maxImages": 0, "maxQuestions": 0, "maximumLeadsEnrichmentRecords": 0,
    }
    url = "https://api.apify.com/v2/acts/compass~crawler-google-places/run-sync-get-dataset-items?timeout=280"
    status, body = http_json(url, data=payload, headers={"Authorization": f"Bearer {tok}"}, timeout=300)
    if status not in (200, 201) or not isinstance(body, list):  # run-sync-get-dataset-items answers 201
        print(f"Apify failed: status={status} body={body}", file=sys.stderr)
        return 3
    write_json(raw, body)
    rows = places_to_seed(body)
    write_seed(run, rows)
    print(f"{len(body)} places -> {len(rows)} businesses -> {run / 'seed.csv'}")
    return 0


# ---------------------------------------------------------------- enrich

def cmd_enrich(a) -> int:
    run = Path(a.run)
    env = load_env()
    psi = need_key(env, "PAGESPEED_API_KEY")
    hunter = env.get("HUNTER_API_KEY", "")
    out_path = run / "raw" / "enrichment.json"
    existing = {enrichment_key(r): r for r in (json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else [])}
    results = []
    for row in read_seed(run):
        key = business_key(row)
        if key in existing and not a.force:
            results.append(existing[key])
            continue
        rec = {"key": key, "business_name": row["business_name"], "website": row.get("website", "")}
        site = row.get("website", "")
        if site:
            q = urllib.parse.urlencode({"url": site, "strategy": "mobile", "key": psi})
            s, b = http_json(f"https://www.googleapis.com/pagespeedonline/v5/runPagespeed?{q}", timeout=150)
            if s == 200:
                lh = b.get("lighthouseResult", {})
                rec["pagespeed_mobile"] = round((lh.get("categories", {}).get("performance", {}).get("score") or 0) * 100)
                rec["largest_paint"] = lh.get("audits", {}).get("largest-contentful-paint", {}).get("displayValue")
            else:
                rec["pagespeed_error"] = f"{s}"
            dom = domain_of(site)
            free_host = any(dom.endswith(h) for h in (".chatgpt.site", ".wixsite.com", ".square.site", ".godaddysites.com", ".business.site", ".webflow.io"))
            if hunter and not row.get("email") and not free_host:
                q = urllib.parse.urlencode({"domain": dom, "api_key": hunter, "limit": 5})
                s, b = http_json(f"https://api.hunter.io/v2/domain-search?{q}")
                if s == 200:
                    rec["hunter_emails"] = [
                        {"email": e.get("value"), "type": e.get("type"), "confidence": e.get("confidence"), "position": e.get("position")}
                        for e in b.get("data", {}).get("emails", [])
                    ]
                else:
                    rec["hunter_error"] = f"{s}"
        results.append(rec)
        print(json.dumps(rec, ensure_ascii=False))
    write_json(out_path, results)
    print(f"saved {out_path}")
    return 0


# ---------------------------------------------------------------- prepare

def best_email(row: dict, enr: dict) -> tuple[str, str]:
    if row.get("email"):
        return row["email"], "published on their website/Google profile"
    for e in enr.get("hunter_emails") or []:
        if e.get("email") and (e.get("confidence") or 0) >= HUNTER_MIN_CONFIDENCE:
            return e["email"], f"Hunter, confidence {e.get('confidence')}"
    return "", ""


def load_audit(run: Path) -> dict[str, dict]:
    path = run / "audit" / "leads_ranked.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data if isinstance(data, list) else data.get("leads", [])
    out = {}
    for it in items:
        # run_pipeline.py writes [{"lead": {...}, "audit": {...}}]; flat rows are accepted too.
        lead, aud = (it.get("lead", it), it.get("audit", it))
        key = domain_of(lead.get("website", "")) or "name:" + slug(lead.get("business_name", ""))
        out[key] = aud
    return out


def cmd_prepare(a) -> int:
    run = Path(a.run)
    review_path = run / "review.json"
    if review_path.exists() and not a.force:
        raise InputError(f"{review_path} already exists and may hold agent work. Edit it, or pass --force to rebuild (it overwrites).")
    seed = read_seed(run)
    enrich_path = run / "raw" / "enrichment.json"
    enrich = {enrichment_key(r): r for r in (json.loads(enrich_path.read_text(encoding="utf-8")) if enrich_path.exists() else [])}
    audit = load_audit(run)
    opp_path = run / "raw" / "opportunities.json"
    opps = {o["key"]: o for o in (read_json(opp_path, "")["businesses"] if opp_path.exists() else [])}
    entries = []
    for row in seed:
        key = business_key(row)
        enr = enrich.get(key, {})
        opp = opps.get(key, {})
        aud = audit.get(domain_of(row.get("website", "")) or "name:" + slug(row["business_name"]), {})
        email, email_source = best_email(row, enr)
        entries.append({
            "key": key,
            "business_name": row["business_name"],
            "facts": {
                "niche": row.get("niche"), "city": row.get("city"), "website": row.get("website"),
                "rating": row.get("rating"), "review_count": row.get("review_count"), "notes": row.get("notes"),
                "google_order_or_booking": row.get("google_order_or_booking"), "google_menu_url": row.get("google_menu_url"),
                "pipeline_gap_type": aud.get("gap_type"), "pipeline_segment": aud.get("lead_segment"),
                "pipeline_audit": f"audit/audits/{aud['slug']}.md" if aud.get("slug") else None,
                "pagespeed_mobile": enr.get("pagespeed_mobile"), "largest_paint": enr.get("largest_paint"),
                "opportunities": [{k: o[k] for k in ("id", "title", "confidence", "evidence", "offer", "question", "score")}
                                  for o in opp.get("opportunities", [])],
                "counter_evidence": opp.get("counter_evidence", []),
                "review_reply_rate": (opp.get("reviews") or {}).get("reply_rate"),
            },
            "chosen_opportunity": "",
            "contact": {
                "email": email, "email_source": email_source,
                "instagram": ig_handle(row.get("instagram", "")),
                "phone": row.get("phone", ""),
            },
            "verdict": None,
            "verified_gap": "",
            "evidence": [],
            "messages": {"email_subject": "", "email_body": "", "dm": "", "call_opener": ""},
        })
    write_json(review_path, {"schema_version": 1, "instructions": (
        "For each business: open the live site (browser), confirm or reject the pipeline gap, then set "
        "verdict to 'pitch' or 'skip'. For 'pitch' fill verified_gap (one sentence, only what you saw), "
        "evidence (URLs/observations), and the message for the channel it will use: email_subject+email_body "
        "if contact.email, else dm if contact.instagram, else call_opener. Messages may only claim what "
        "verified_gap and facts support. If facts.opportunities is filled, set chosen_opportunity to the id you "
        "confirmed (a 'hypothesis' one only after seeing it in a real browser); the message cites the fact, then "
        "asks the finding's question; it never diagnoses lost revenue or promises results."), "businesses": entries})
    print(f"wrote {review_path} with {len(entries)} businesses; verdicts are empty until the agent fills them")
    return 0


# ---------------------------------------------------------------- route

def load_ledger(path: Path | None) -> list[dict]:
    if not path or not path.exists():
        return []
    events = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise InputError(f"{path} line {i} is not valid JSON ({e}). Fix or remove that line.") from e
    return events


def contact_keys(entry: dict) -> set[str]:
    c = entry.get("contact", {})
    keys = {entry["key"]}
    if c.get("instagram"):
        keys.add("ig:" + c["instagram"].lower())
    if digits(c.get("phone", "")):
        keys.add("tel:" + digits(c["phone"]))
    if c.get("email"):
        keys.add("email:" + c["email"].lower())
    return keys


def check_text(label: str, text: str, max_len: int, problems: list[str]) -> None:
    if not text.strip():
        problems.append(f"{label} is empty")
    elif len(text) > max_len:
        problems.append(f"{label} is {len(text)} chars (max {max_len}); shorten it")
    elif PLACEHOLDER.search(text):
        problems.append(f"{label} contains a placeholder ({PLACEHOLDER.search(text).group(0)!r}); replace it with real text")
    elif OVERCLAIM.search(text):
        problems.append(f"{label} claims {OVERCLAIM.search(text).group(0)!r}; ask about the pain instead of asserting it or promising results")


def route_entry(e: dict, suppressed: set[str]) -> tuple[str, list[str]]:
    """Return (channel, problems). channel in email|instagram_dm|phone|unreachable|skip|suppressed."""
    name = e.get("business_name", e.get("key"))
    verdict = e.get("verdict")
    if verdict not in VERDICTS:
        return "", [f"{name}: verdict is {verdict!r}; set it to 'pitch' or 'skip' after checking the live site"]
    if contact_keys(e) & suppressed:
        return "suppressed", []
    if verdict == "skip":
        return "skip", []
    problems = []
    if not (e.get("verified_gap") or "").strip():
        problems.append(f"{name}: verdict is 'pitch' but verified_gap is empty; write the one gap you confirmed on the live page")
    if not e.get("evidence"):
        problems.append(f"{name}: verdict is 'pitch' but evidence is empty; add the URL or observation that proves the gap")
    opp_ids = {o.get("id") for o in (e.get("facts") or {}).get("opportunities") or []}
    chosen = e.get("chosen_opportunity") or ""
    if chosen and chosen not in opp_ids:
        problems.append(f"{name}: chosen_opportunity {chosen!r} is not one of the scanned findings {sorted(opp_ids)}")
    c, m = e.get("contact", {}), e.get("messages", {})
    if c.get("email"):
        channel = "email"
        check_text(f"{name}: messages.email_subject", m.get("email_subject", ""), EMAIL_SUBJECT_MAX, problems)
        check_text(f"{name}: messages.email_body", m.get("email_body", ""), EMAIL_BODY_MAX, problems)
    elif c.get("instagram"):
        channel = "instagram_dm"
        check_text(f"{name}: messages.dm", m.get("dm", ""), DM_MAX, problems)
    elif c.get("phone"):
        channel = "phone"
        check_text(f"{name}: messages.call_opener", m.get("call_opener", ""), DM_MAX, problems)
    else:
        channel = "unreachable"
    return channel, problems


DM_HTML_HEAD = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>DM list {date}</title>
<style>
body{{font-family:system-ui,-apple-system,Segoe UI,sans-serif;margin:0;background:#0f1115;color:#e8eaed}}
header{{padding:18px 16px 6px}} h1{{font-size:20px;margin:0}} .sub{{color:#9aa0a6;font-size:13px;margin-top:4px}}
.card{{background:#181b21;border:1px solid #2a2f37;border-radius:14px;margin:12px;padding:14px}}
.name{{font-weight:650;font-size:17px}} .why{{color:#9aa0a6;font-size:13px;margin:6px 0 10px}}
.msg{{white-space:pre-wrap;background:#0f1115;border:1px solid #2a2f37;border-radius:10px;padding:10px;font-size:15px;line-height:1.4}}
.row{{display:flex;gap:8px;margin-top:10px}} a.btn,button{{flex:1;text-align:center;padding:12px;border-radius:10px;font-size:15px;font-weight:600;text-decoration:none;border:0;cursor:pointer}}
button{{background:#2d6cdf;color:#fff}} a.btn{{background:#262a31;color:#e8eaed}} .done{{opacity:.45}}
.rule{{color:#9aa0a6;font-size:12px;padding:0 16px 24px}}
</style></head><body>
<header><h1>Instagram DMs to send ({count})</h1>
<div class="sub">{date} · tap Copy, then Open DM, paste, send. Max 10–15 a day.</div></header>
"""

DM_HTML_CARD = """<div class="card" id="c{i}">
<div class="name">{name}</div>
<div class="why">@{handle} · {why}</div>
<div class="msg" id="m{i}">{msg}</div>
<div class="row"><button onclick="cp({i})">Copy</button><a class="btn" href="https://ig.me/m/{handle}">Open DM</a><a class="btn" href="https://www.instagram.com/{handle}/">Profile</a></div>
</div>
"""

DM_HTML_TAIL = """<div class="rule">Sent by a person, never a bot: Instagram's API can't start a conversation and bulk DM tools get accounts banned.
After sending, tell the agent which ones went out so they're recorded and never messaged twice.</div>
<script>
function cp(i){{const t=document.getElementById('m'+i).innerText;navigator.clipboard.writeText(t).then(()=>{{document.getElementById('c'+i).classList.add('done');}});}}
</script></body></html>
"""


def cmd_route(a) -> int:
    run = Path(a.run)
    as_of = dt.date.fromisoformat(a.as_of)
    review = read_json(run / "review.json", "Run `prepare`, then have the agent fill verdicts and messages.")
    entries = review.get("businesses", [])
    if not entries:
        raise InputError(f"{run / 'review.json'} has no businesses. Run `prepare` again.")
    ledger = load_ledger(Path(a.ledger) if a.ledger else None)
    suppressed = set()
    for ev in ledger:
        suppressed.update(k for k in ev.get("keys", []) if k)

    routed, problems = [], []
    for e in entries:
        channel, probs = route_entry(e, suppressed)
        problems.extend(probs)
        routed.append({**e, "channel": channel})
    if problems:
        print("route stopped: fix these in review.json, then rerun route", file=sys.stderr)
        for p in problems:
            print(" - " + p, file=sys.stderr)
        return 2

    by = {ch: [r for r in routed if r["channel"] == ch] for ch in ("email", "instagram_dm", "phone", "unreachable", "skip", "suppressed")}
    write_json(run / "routed.json", {"as_of": as_of.isoformat(), "counts": {k: len(v) for k, v in by.items()}, "businesses": routed})

    # Instagram DM list (markdown + phone-friendly html)
    md = [f"# Instagram DM list - {as_of}", "",
          "Send these yourself from Instagram (copy, open DM, paste). Nothing was sent by the system.", ""]
    for r in by["instagram_dm"]:
        h = r["contact"]["instagram"]
        md += [f"## {r['business_name']} - [@{h}](https://www.instagram.com/{h}/)", "",
               f"Why: {r['verified_gap']}", "", f"Open DM: https://ig.me/m/{h}", "", "```text", r["messages"]["dm"], "```", ""]
    if not by["instagram_dm"]:
        md.append("No DMs today.")
    (run / "DM_LIST.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    cards = "".join(DM_HTML_CARD.format(i=i, name=html.escape(r["business_name"]), handle=html.escape(r["contact"]["instagram"]),
                                        why=html.escape(r["verified_gap"]), msg=html.escape(r["messages"]["dm"]))
                    for i, r in enumerate(by["instagram_dm"]))
    (run / "dm_list.html").write_text(DM_HTML_HEAD.format(date=as_of, count=len(by["instagram_dm"])) + cards + DM_HTML_TAIL.format(), encoding="utf-8")

    # Email drafts (review artifact only; no sending is wired)
    em = [f"# Email drafts - {as_of}", "", "DRAFTS ONLY. Not sent. Sending is not wired (CONSTRAINTS: do not auto-send outreach).", ""]
    for r in by["email"]:
        em += [f"## {r['business_name']}", "", f"- To: {r['contact']['email']} ({r['contact']['email_source']})",
               f"- Why: {r['verified_gap']}"] + ([f"- Opportunity: {r['chosen_opportunity']}"] if r.get("chosen_opportunity") else []) + [
               f"- Subject: {r['messages']['email_subject']}", "", "```text", r["messages"]["email_body"], "```", ""]
    (run / "EMAIL_DRAFTS.md").write_text("\n".join(em) + "\n", encoding="utf-8")

    # Phone list
    ph = [f"# Phone list - {as_of}", "", "No email or Instagram found. Call only if you choose to.", ""]
    for r in by["phone"]:
        ph += [f"## {r['business_name']} - {r['contact']['phone']}", "", f"Why: {r['verified_gap']}", "", f"Opener: {r['messages']['call_opener']}", ""]
    (run / "PHONE_LIST.md").write_text("\n".join(ph) + "\n", encoding="utf-8")

    summary = [f"# Route summary - {as_of}", "", "| Channel | Count | Businesses |", "|---|---|---|"]
    for ch, rows in by.items():
        summary.append(f"| {ch} | {len(rows)} | {', '.join(r['business_name'] for r in rows) or '-'} |")
    summary += ["", "Outputs: DM_LIST.md, dm_list.html, EMAIL_DRAFTS.md, PHONE_LIST.md, routed.json.",
                "Nothing was sent. Record each DM/email/call that a person actually sends with `record`."]
    (run / "ROUTE_SUMMARY.md").write_text("\n".join(summary) + "\n", encoding="utf-8")
    print("\n".join(summary))
    return 0


# ---------------------------------------------------------------- record

OUTCOMES = {"sent", "replied", "interested", "booked", "not_now", "not_interested", "do_not_contact", "bounced"}
CHANNELS = {"email", "instagram_dm", "phone", "contact_form"}  # contact_form: a person submits the business's own website form


def cmd_record(a) -> int:
    if a.outcome not in OUTCOMES:
        raise InputError(f"--outcome {a.outcome!r} is not one of {sorted(OUTCOMES)}")
    if a.channel not in CHANNELS:
        raise InputError(f"--channel {a.channel!r} is not one of {sorted(CHANNELS)}")
    dt.date.fromisoformat(a.on)
    run = Path(a.run) if a.run else None
    keys = {a.key}
    if run:
        routed = read_json(run / "routed.json", "Run `route` first, or omit --run and pass the key only.")
        match = [r for r in routed["businesses"] if r["key"] == a.key]
        if not match:
            raise InputError(f"key {a.key!r} not in {run / 'routed.json'}. Use a key from that file.")
        keys = contact_keys(match[0])
    ev = {"on": a.on, "key": a.key, "keys": sorted(keys), "channel": a.channel, "outcome": a.outcome, "notes": a.notes or ""}
    path = Path(a.ledger)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    print(f"recorded {a.key} {a.channel} {a.outcome} -> {path}")
    return 0


# ---------------------------------------------------------------- cli

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("find"); f.add_argument("--run", required=True); f.add_argument("--query", required=True, action="append", help="repeat for several searches")
    f.add_argument("--location", required=True); f.add_argument("--max", type=int, default=20)
    f.add_argument("--reviews", type=int, default=10); f.add_argument("--force", action="store_true")
    e = sub.add_parser("enrich"); e.add_argument("--run", required=True); e.add_argument("--force", action="store_true")
    pr = sub.add_parser("prepare"); pr.add_argument("--run", required=True); pr.add_argument("--force", action="store_true")
    r = sub.add_parser("route"); r.add_argument("--run", required=True); r.add_argument("--as-of", required=True); r.add_argument("--ledger")
    rc = sub.add_parser("record"); rc.add_argument("--ledger", required=True); rc.add_argument("--key", required=True)
    rc.add_argument("--channel", required=True); rc.add_argument("--outcome", required=True); rc.add_argument("--on", required=True)
    rc.add_argument("--run"); rc.add_argument("--notes")
    a = p.parse_args(argv)
    try:
        return {"find": cmd_find, "enrich": cmd_enrich, "prepare": cmd_prepare, "route": cmd_route, "record": cmd_record}[a.cmd](a)
    except InputError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    except ValueError as err:
        print(f"error: {err} (dates are YYYY-MM-DD)", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
