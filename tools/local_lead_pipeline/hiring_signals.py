"""Find businesses hiring for office work, from Job Bank Canada's public search.

A job ad names the paperwork in the company's own words and shows it has a budget for it.
Free, no key. Read-only. Used by workflows/outreach_router.md, "Higher-paying track".

  python -I hiring_signals.py search --city-id 22409 --out <run>/raw/hiring.json   # 22409 = Ottawa
  python -I hiring_signals.py read --id 50857553                                  # one ad's text

Other city ids: https://www.jobbank.gc.ca/core/ta-cityprovsuggest_en/select?q=<city>&wt=json
The site asks for 5 s between requests and cut us off after about 50 on 2026-12-03, so this waits
10 s, caps one run at 15 searches and stops at the first refusal. Don't retry around a refusal.
"""
from __future__ import annotations

import argparse
import html
import json
import pathlib
import re
import sys
import time
import urllib.parse
import urllib.request

BASE = "https://www.jobbank.gc.ca/jobsearch"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"}
DELAY, MAX_TERMS = 10, 15
TERMS = ["accounts payable", "accounting clerk", "bookkeeper", "office administrator", "administrative assistant",
         "estimator", "scheduler", "service coordinator", "project coordinator", "inside sales", "sales assistant",
         "invoicing", "purchasing", "property administrator", "quotes"]


def text(fragment: str) -> str:
    fragment = re.sub(r"<(script|style).*?</\1>", "", fragment, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def weak_signal(salary: str) -> bool:
    """Ads at about $36-$38.50 an hour for junior roles are often posted for immigration paperwork."""
    m = re.match(r"\$(\d+(?:\.\d+)?)", salary)
    return bool(m and "hourly" in salary and 36 <= float(m[1]) <= 38.5)


def parse(page: str) -> dict:
    jobs = {}
    for art in re.findall(r"<article.*?</article>", page, re.S):
        job = re.search(r"/jobsearch/jobposting/(\d+)", art)
        if not job:
            continue
        def field(cls: str) -> str:
            m = re.search(rf'class="{cls}">(.*?)</(?:li|span)>\s*(?=<|$)', art, re.S)
            return text(m[1]) if m else ""
        salary = re.search(r'class="salary">(.*?)</li>', art, re.S)
        location = re.search(r'class="location">(.*?)</li>', art, re.S)
        pay = text(salary[1]).replace("Salary", "").strip() if salary else ""
        jobs[job[1]] = {"employer": field("business"), "title": field("noctitle"), "date": field("date"),
                        "location": text(location[1]).replace("Location", "").strip() if location else "",
                        "salary": pay, "weak_signal": weak_signal(pay), "url": f"{BASE}/jobposting/{job[1]}"}
    return jobs


def fetch(url: str) -> str:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as resp:
        return resp.read().decode("utf-8", "replace")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search")
    s.add_argument("--city-id", required=True)
    s.add_argument("--out", required=True, type=pathlib.Path)
    s.add_argument("--term", action="append", help="replaces the default list; repeatable")
    r = sub.add_parser("read")
    r.add_argument("--id", required=True)
    args = ap.parse_args()
    if args.cmd == "read":
        page = fetch(f"{BASE}/jobposting/{args.id}")
        main_part = re.search(r"<main.*?</main>", page, re.S)
        print(text(main_part[0] if main_part else page)[:4000])
        return
    found: dict = {}
    for n, term in enumerate((args.term or TERMS)[:MAX_TERMS]):
        if n:
            time.sleep(DELAY)
        query = urllib.parse.urlencode({"searchstring": term, "mid": args.city_id, "sort": "D"})
        try:
            jobs = parse(fetch(f"{BASE}/jobsearch?{query}"))
        except OSError as err:
            print(f"stopped at '{term}': {err}. Keeping what was found; try again another day.")
            break
        for key, job in jobs.items():
            found.setdefault(key, {**job, "term": term})
        print(f"{term}: {len(jobs)}")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(found, ensure_ascii=False, indent=1), encoding="utf-8")
    for job in sorted(found.values(), key=lambda j: j["employer"].lower()):
        print(" | ".join([job["employer"], job["title"], job["location"], job["salary"], job["date"]]
                         + (["weak signal"] if job["weak_signal"] else [])))


if __name__ == "__main__":
    main()
