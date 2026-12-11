#!/usr/bin/env python3
"""Evidence-first automation prospecting. Local files only; never contacts anyone.

Python >=3.10, stdlib only. See AUTOMATION.md for the input contract and commands.
Research is agent-led; this CLI validates, deduplicates, ranks and prepares internal
briefs. A persistent JSONL ledger carries callback, rejection and suppression state
across batches. The tool cannot verify a business or confirm its pain hypothesis.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

OUTCOMES = {"no_answer", "callback", "discovery_booked", "not_fit", "do_not_call"}
KINDS = {"identity", "contact", "workflow", "demand", "counterevidence"}
METHODS = {"live_page", "browser", "search_snippet"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def day(value):
    return dt.date.fromisoformat(value)


def host(url):
    parsed = urlsplit(url)
    require(parsed.scheme in {"http", "https"} and parsed.hostname, f"Invalid public URL: {url!r}; use http(s) with a hostname")
    return parsed.hostname.lower().removeprefix("www.")


def keys(row):
    digits = re.sub(r"\D", "", row["phone"])
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return {"id:" + row["id"], "domain:" + host(row["website"]), "phone:" + digits}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def load_batch(path, as_of):
    data = read_json(path)
    require(data.get("schema_version") == 1, "schema_version must be 1; use the documented automation batch contract")
    for field in ("campaign", "geography", "owner"):
        require(nonempty(data.get(field)), f"Batch needs nonempty {field}")
    require(isinstance(data.get("queries"), list) and all(nonempty(q) for q in data["queries"]), "queries must be a list of search strings")
    require(isinstance(data.get("candidates"), list) and data["candidates"], "Batch needs a nonempty candidates list")
    ids = set()
    for row in data["candidates"]:
        label = row.get("id", "unknown")
        for field in ("id", "business_name", "sector", "geography", "website", "phone", "contact_role", "fit_reason", "observed_fact", "pain_hypothesis", "validation_question", "disqualify_if", "call_opener"):
            require(nonempty(row.get(field)), f"{label}: missing nonempty {field}")
        require(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", row["id"]), f"{label}: id must be a safe lowercase slug")
        require(row["id"] not in ids, f"{label}: duplicate id; merge the research rows")
        ids.add(row["id"])
        require(len(re.sub(r"\D", "", row["phone"])) in {10, 11}, f"{label}: use a complete North American public business phone")
        host(row["website"])
        require(row.get("delivery_scope") in {"low", "moderate", "high"}, f"{label}: delivery_scope must be low/moderate/high, with rationale in fit_reason")
        require(type(row.get("research_hold")) is bool, f"{label}: research_hold must be true/false")
        require(nonempty(row.get("hold_reason")) if row["research_hold"] else True, f"{label}: held research needs hold_reason")
        require(row.get("verification_status", "unverified") == "unverified", f"{label}: tool inputs must remain unverified; keep human verdicts in separate review notes")
        require(isinstance(row.get("evidence"), list) and row["evidence"], f"{label}: evidence must be a nonempty list")
        sources = {}
        for evidence in row["evidence"]:
            eid = evidence.get("id")
            require(nonempty(eid) and eid not in sources, f"{label}: evidence IDs must be nonempty and unique")
            host(evidence.get("url", ""))
            require(evidence.get("kind") in KINDS, f"{label}/{eid}: unknown evidence kind")
            require(evidence.get("method") in METHODS, f"{label}/{eid}: method must distinguish page reads from snippets")
            require(nonempty(evidence.get("observation")), f"{label}/{eid}: evidence needs a dated, paraphrased observation")
            require(day(evidence.get("observed_on", "")) <= as_of, f"{label}/{eid}: observed_on cannot be in the future")
            if evidence["kind"] == "demand":
                require(evidence.get("strength") in {"self_reported", "independent"}, f"{label}/{eid}: demand strength must distinguish business claims from independent evidence")
                if evidence["strength"] == "independent":
                    require(host(evidence["url"]) != host(row["website"]), f"{label}/{eid}: own-site testimonials are self_reported, not independent")
            sources[eid] = evidence
        for field, kind in (("identity_evidence", "identity"), ("phone_evidence", "contact"), ("fact_evidence", "workflow")):
            refs = row.get(field)
            require(isinstance(refs, list) and refs, f"{label}: {field} needs source IDs")
            require(all(ref in sources and sources[ref]["kind"] == kind for ref in refs), f"{label}: {field} references missing/wrong-kind sources")
        for field in ("counter_evidence", "next_questions"):
            require(isinstance(row.get(field), list) and row[field] and all(nonempty(v) for v in row[field]), f"{label}: {field} needs a nonempty list; explicitly record unknowns")
        for field in ("workflow", "first_step", "ai_role", "deterministic_role", "measure", "prerequisites"):
            require(nonempty(row.get("pilot", {}).get(field)), f"{label}: pilot needs {field}")
    return data


def ledger_events(path):
    path = Path(path)
    if not path.exists():
        return []
    events = []
    for index, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        event = json.loads(line)
        require(event.get("outcome") in OUTCOMES and isinstance(event.get("keys"), list) and event["keys"], f"Ledger line {index}: invalid outcome/identity keys; repair before building")
        day(event["on"])
        if event["outcome"] == "callback":
            day(event["followup_on"])
        events.append(event)
    return events


def classify(row, events, as_of):
    evidence = row["evidence"]
    # These are evidence/feasibility points, not conversion probabilities or ROI.
    independent = any(e["kind"] == "demand" and e["strength"] == "independent" and e["method"] != "search_snippet" and (as_of-day(e["observed_on"])).days <= 30 for e in evidence)
    demand = any(e["kind"] == "demand" for e in evidence)
    score = (3 if independent else 1 if demand else 0) + {"low": 3, "moderate": 2, "high": 0}[row["delivery_scope"]]
    score += 2 if all(any(e["id"] == ref and e["method"] != "search_snippet" for e in evidence) for ref in row["fact_evidence"]) else 0
    score += 1 if all(any(e["id"] == ref and e["method"] != "search_snippet" for e in evidence) for ref in row["phone_evidence"]) else 0
    own_keys = keys(row)
    matching = [e for e in events if own_keys.intersection(e["keys"])]
    require(all(day(e["on"]) <= as_of for e in matching), f"{row['id']}: --as-of predates a ledger event; use today's actual research date")
    # DNC is permanent in this tool, even if a later event accidentally says callback.
    if any(e["outcome"] == "do_not_call" for e in matching):
        queue, reason = "suppressed", "Do-not-call ledger match by ID, domain or phone"
    elif matching and matching[-1]["outcome"] in {"not_fit", "discovery_booked"}:
        queue, reason = "closed", matching[-1]["outcome"]
    elif matching and matching[-1]["outcome"] == "callback" and day(matching[-1]["followup_on"]) > as_of:
        queue, reason = "scheduled", "Callback on " + matching[-1]["followup_on"]
    else:
        referenced = set(row["identity_evidence"] + row["phone_evidence"] + row["fact_evidence"])
        fresh = all((as_of-day(e["observed_on"])).days <= 30 and e["method"] != "search_snippet" for e in evidence if e["id"] in referenced)
        if row["research_hold"] or not fresh:
            queue, reason = "research_hold", row.get("hold_reason") or "Refresh identity, phone and workflow sources in a live page/browser; snippets or sources older than 30 days cannot enter review queue"
        else:
            queue, reason = "human_review", "Confirm identity, demand, observed process and business-number calling eligibility before calling"
    result = {**row, "verification_status": "unverified", "pain_status": "hypothesis", "research_score": score, "demand_independent_page_read": independent, "queue": queue, "queue_reason": reason}
    if queue in {"suppressed", "closed"}:
        result.update(call_opener="", validation_question="", next_questions=[])
    return result


def text_cell(value):
    return str(value).replace("|", "\\|").replace("\n", " ")


def brief(row):
    p = row["pilot"]
    lines = [f"# {row['business_name']}", "", "INTERNAL RESEARCH / DO NOT SEND. Human verification required. Pain remains a hypothesis.", "", f"- Queue: {row['queue']} — {row['queue_reason']}", f"- Public business phone: {row['phone']} (sources: {', '.join(row['phone_evidence'])})", f"- Website: {row['website']}", f"- Area / sector: {row['geography']} / {row['sector']}", f"- Ask for: {row['contact_role']}", f"- Fit: {row['fit_reason']}", "", "## What is observable", "", row["observed_fact"] + " (" + ", ".join(row["fact_evidence"]) + ")", "", "## Pain hypothesis to test", "", row["pain_hypothesis"], "", "## Counter-evidence / unknowns", ""]
    lines += ["- " + item for item in row["counter_evidence"]]
    lines += ["", "## Call preparation — use only after human review", "", row["call_opener"], "", row["validation_question"], ""]
    lines += ["- " + item for item in row["next_questions"]]
    lines += ["", "## Smallest pilot, if the pain is confirmed", "", f"- Workflow: {p['workflow']}", f"- First step: {p['first_step']}", f"- AI role: {p['ai_role']}", f"- Rules/integrations: {p['deterministic_role']}", f"- Measure: {p['measure']}", f"- Prerequisites: {p['prerequisites']}", f"- Stop/disqualify: {row['disqualify_if']}", "", "## Sources", ""]
    lines += [f"- {e['id']} — [{e['kind']}]({e['url']}), read {e['observed_on']}, {e['method']}: {e['observation']}" for e in row["evidence"]]
    return "\n".join(lines) + "\n"


def rendered(data, rows):
    lines = [f"# {data['campaign']}", "", "Research candidates, not verified leads. These are review priorities, not confirmed business problems. Read each brief and counter-evidence before calling.", "", "| Priority | Business | Phone | Queue | Question to investigate | Brief |", "| ---: | --- | --- | --- | --- | --- |"]
    eligible = [r for r in rows if r["queue"] not in {"suppressed", "closed"}]
    for rank, row in enumerate(eligible, 1):
        lines.append(f"| {rank} | {text_cell(row['business_name'])} | {text_cell(row['phone'])} | {row['queue']} | {text_cell(row['validation_question'])} | [Brief](briefs/{row['id']}.md) |")
    lines += ["", f"Suppressed/closed: {len(rows)-len(eligible)}. No brief or call opener is generated for these records.", "", "A research score (0–9) measures source completeness, independent demand evidence and estimated delivery scope. It does not establish budget, buying intent, company size or pain severity."]
    return "\n".join(lines) + "\n"


def build(seed, ledger, out, as_of):
    data = load_batch(seed, as_of)
    events = ledger_events(ledger)
    rows, duplicates, seen = [], [], set()
    for row in data["candidates"]:
        identity = keys(row) - {"id:" + row["id"]}
        if identity.intersection(seen):
            duplicates.append(row["id"])
            continue
        seen.update(identity)
        rows.append(classify(row, events, as_of))
    rows.sort(key=lambda r: ({"human_review": 0, "scheduled": 1, "research_hold": 2, "closed": 3, "suppressed": 4}[r["queue"]], -r["research_score"], r["id"]))
    out = Path(out)
    # A fresh output directory prevents yesterday's suppressed brief surviving a rerun.
    require(not out.exists(), f"Output already exists: {out}. Use a new dated/build folder; historical briefs are not a current call queue")
    out.mkdir(parents=True)
    (out / "briefs").mkdir()
    (out / "candidates_ranked.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / "CALL_QUEUE.md").write_text(rendered(data, rows), encoding="utf-8")
    for row in rows:
        if row["queue"] not in {"suppressed", "closed"}:
            (out / "briefs" / (row["id"] + ".md")).write_text(brief(row), encoding="utf-8")
    manifest = {"schema_version": 1, "seed": str(Path(seed).resolve()), "seed_sha256": hashlib.sha256(Path(seed).read_bytes()).hexdigest(), "ledger": str(Path(ledger).resolve()), "ledger_sha256": hashlib.sha256(Path(ledger).read_bytes() if Path(ledger).exists() else b"").hexdigest(), "as_of": str(as_of), "campaign": data["campaign"], "count": len(rows), "duplicates": duplicates}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    summary = f"# Run summary\n\n- Campaign: {data['campaign']}\n- Research date: {as_of}\n- Source strategy: agent-led public-business research; no paid APIs.\n- Input: {manifest['seed']}\n- Ledger: {manifest['ledger']}\n- Input candidates: {len(data['candidates'])}; unique: {len(rows)}; duplicates omitted: {duplicates}.\n- Queues: " + ", ".join(f"{q}={sum(r['queue']==q for r in rows)}" for q in ("human_review", "research_hold", "scheduled", "closed", "suppressed")) + "\n- Artifacts: CALL_QUEUE.md, candidates_ranked.json, briefs/, manifest.json.\n- Local generation finished; run check before accepting the artifacts. Human lead verification/call eligibility remains partial.\n- Outreach, form submissions, paid calls, CRM writes and background jobs: none.\n- Next: check this build, then Ali verifies the business, demand, process and phone; record review separately, call manually, log outcome and rebuild to a fresh folder.\n- Do not use an old queue after the ledger or seed changes: check rejects stale builds.\n"
    (out / "run_summary.md").write_text(summary, encoding="utf-8")
    return rows


def check(out):
    out = Path(out)
    manifest = read_json(out / "manifest.json")
    seed, ledger = Path(manifest["seed"]), Path(manifest["ledger"])
    require(hashlib.sha256(seed.read_bytes()).hexdigest() == manifest["seed_sha256"], "Seed changed after generation; rebuild to a new output folder")
    require(hashlib.sha256(ledger.read_bytes() if ledger.exists() else b"").hexdigest() == manifest["ledger_sha256"], "Outcome/suppression ledger changed; this queue is stale. Rebuild before using it")
    data = load_batch(seed, day(manifest["as_of"]))
    rows = read_json(out / "candidates_ranked.json")
    require(len(rows) == manifest["count"], "Ranked count differs from manifest; regenerate the build")
    expected, seen = [], set()
    events = ledger_events(ledger)
    for row in data["candidates"]:
        identity = keys(row) - {"id:" + row["id"]}
        if not identity.intersection(seen):
            expected.append(classify(row, events, day(manifest["as_of"])))
            seen.update(identity)
    require(sorted(rows, key=lambda r:r['id']) == sorted(expected, key=lambda r:r['id']), "Ranked records differ from source and ledger; regenerate instead of editing outputs")
    require((out / "CALL_QUEUE.md").read_text(encoding="utf-8") == rendered(data, rows), "Call queue differs from ranked records; rebuild")
    expected_briefs = {r["id"] + ".md" for r in rows if r["queue"] not in {"suppressed", "closed"}}
    require({p.name for p in (out / "briefs").glob("*.md")} == expected_briefs, "Brief set mismatch; suppressed/closed candidates must not have generated call material")
    for row in rows:
        if row["queue"] not in {"suppressed", "closed"}:
            require((out / "briefs" / (row["id"] + ".md")).read_text(encoding="utf-8") == brief(row), f"Brief for {row['id']} differs from source; rebuild")
    require((out / "run_summary.md").is_file(), "Missing run_summary.md; rebuild")
    return len(rows)


def record(seed, ledger, candidate, outcome, on, followup_on, notes):
    data = load_batch(seed, on)
    row = next((r for r in data["candidates"] if r["id"] == candidate), None)
    require(row is not None, f"Unknown candidate {candidate}; use a candidate ID from the seed")
    require(outcome in OUTCOMES, "Unknown outcome")
    events = ledger_events(ledger)
    require(not any(e["outcome"] == "do_not_call" and keys(row).intersection(e["keys"]) for e in events), "Candidate is permanently suppressed; do not log a new contact event")
    require(not events or on >= max(day(e["on"]) for e in events), "Outcome date predates ledger; append chronological events")
    require(outcome != "callback" or (followup_on and day(followup_on) >= on), "callback requires --followup-on YYYY-MM-DD on or after --on")
    event = {"on": str(on), "candidate_id": candidate, "keys": sorted(keys(row)), "outcome": outcome, "followup_on": followup_on, "notes": notes}
    ledger = Path(ledger)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    for command in ("build", "record"):
        sub = subs.add_parser(command)
        sub.add_argument("--seed", required=True)
        sub.add_argument("--ledger", required=True)
        if command == "build":
            sub.add_argument("--out", required=True)
            sub.add_argument("--as-of", type=day, required=True, help="Actual research date in the user's timezone")
        else:
            sub.add_argument("--candidate", required=True)
            sub.add_argument("--outcome", required=True, choices=sorted(OUTCOMES))
            sub.add_argument("--on", type=day, required=True)
            sub.add_argument("--followup-on")
            sub.add_argument("--notes", default="")
    sub = subs.add_parser("check")
    sub.add_argument("--out", required=True)
    sub = subs.add_parser("queries")
    sub.add_argument("--seed", required=True)
    args = parser.parse_args()
    try:
        if args.command == "build":
            print(f"Built {len(build(args.seed, args.ledger, args.out, args.as_of))} unique candidates; no outreach sent")
        elif args.command == "check":
            print(f"PASS: {check(args.out)} records, source/ledger fingerprints, queue and briefs consistent; human verification still required")
        elif args.command == "record":
            record(args.seed, args.ledger, args.candidate, args.outcome, args.on, args.followup_on, args.notes)
            print("Outcome recorded. Rebuild the queue before using it again")
        else:
            print("\n".join(read_json(args.seed)["queries"]))
        return 0
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
