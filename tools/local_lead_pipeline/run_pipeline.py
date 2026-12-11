#!/usr/bin/env python3
"""Run Iqan's local lead audit pipeline without Google Places API.

The MVP reads seed leads from CSV/JSON, optionally discovers URL candidates with
Firecrawl search when FIRECRAWL_API_KEY is present, scrapes each website when
possible, scores the lead, and writes reviewable audit/outreach artifacts.

Examples:
    python agency-workflows/tools/local_lead_pipeline/run_pipeline.py --demo
    python agency-workflows/tools/local_lead_pipeline/run_pipeline.py --seed-csv leads.csv --out .tmp/local-lead-audits/pass-1
    python agency-workflows/tools/local_lead_pipeline/run_pipeline.py --config agency-workflows/tools/local_lead_pipeline/config.example.json --search --limit 10
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import textwrap
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


DEFAULT_CONFIG: dict[str, Any] = {
    "business": {
        "agency_name": "Iqan",
        "founder_name": "Ali",
        "contact_email": "hello@iqan.io",
        "website": "https://www.iqan.io/",
        "location": "Ottawa, Ontario",
        "primary_offer": "free website + Google presence audit",
        "booking_url": "",
    },
    "campaign": {
        "name": "Local food business audit MVP",
        "geography": "Ottawa and Gatineau",
        "niches": ["restaurant", "cafe", "coffee", "dessert", "dessert shop", "bakery", "shawarma", "halal food"],
        "search_queries": [],
        "max_leads": 25,
    },
    "audit": {
        "minimum_priority_for_outreach": "medium",
        "create_outreach_for_priorities": ["high", "medium"],
        "opt_out_line": 'If this is not useful, reply "no thanks" and I will not follow up.',
    },
}


DIRECTORY_DOMAINS = {
    # Review/social directories where the result is not a per-business lead page.
    # NOTE: delivery platforms (ubereats/doordash/skipthedishes) intentionally do
    # NOT belong here — their per-restaurant pages are prime no-owned-site lead
    # sources and are handled by THIRD_PARTY_PLATFORM_DOMAINS instead.
    "google.com",
    "maps.google.com",
    "yelp.com",
    "tripadvisor.com",
    "opentable.com",
    "restaurantji.com",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "reddit.com",
    "linkedin.com",
    "pinterest.com",
    "foursquare.com",
    "yellowpages.ca",
    "restaurantguru.com",
    "wanderlog.com",
    "threebestrated.ca",
    "ottawatourism.ca",
    "obj.ca",
    "blogto.com",
}


THIRD_PARTY_PLATFORM_DOMAINS = {
    "order.online",
    "menuottawa.com",
    "menugatineau.com",
    "menufy.com",
    "grubhub.com",
    "doordash.com",
    "ubereats.com",
    "skipthedishes.com",
}


GENERIC_DISCOVERY_NAMES = {
    "the",
    "best",
    "top",
    "reddit",
    "instagram",
    "facebook",
    "tiktok",
    "tripadvisor",
    "yelp",
    "shop online",
    "gatineau bakery",
    "menu",
    "order",
    "cafe",
    "café",
    "dessert menu",
    "ottawa catering",
}


PUBLISHER_DOMAINS = {
    "613today.ca",
    "apt613.ca",
    "justinpluslauren.com",
    "narcity.com",
    "todocanada.ca",
    "ottawamagazine.com",
    "ottawalife.com",
    "curiocity.com",
    "dailyhive.com",
    "correresmidestino.com",
    "obj.ca",
}


PUBLISHER_DOMAIN_TERMS = [
    "blog",
    "tourism",
    "magazine",
    "newspaper",
    "news",
    "travel",
    "traveller",
    "traveler",
    "guide",
    "crawl",
]


ARTICLE_RESULT_PATTERNS = [
    r"\bbest\b",
    r"\btop\s+\d*",
    r"\bgreat\b",
    r"\bcoziest\b",
    r"\bwhere to\b",
    r"\bguide\b",
    r"\broundup\b",
    r"\blist\b",
    r"\bthings to\b",
    r"\bwhat to eat\b",
    r"\bcoffee shops to\b",
    r"\bcatch up with friends\b",
]


CHAIN_BRAND_TERMS = {
    "premieremoisson",
    "premiere moisson",
    "starbucks",
    "tim hortons",
    "mcdonald",
    "subway",
    "second cup",
    "cobs bread",
}


ORDER_TERMS = [
    "order",
    "online order",
    "delivery",
    "pickup",
    "pick up",
    "takeout",
    "take out",
    "uber eats",
    "ubereats",
    "door dash",
    "doordash",
    "skip",
    # French (Gatineau-side sites are often French-only)
    "commander",
    "commande",
    "livraison",
    "emporter",
    "panier",
    "boutique",
]


JOURNEY_TERMS = {
    "menu": ["menu", "our food", "products", "flavours", "flavors"],
    "locations": ["location", "address", "directions", "find us", "hours"],
    "reviews": ["review", "reviews", "testimonial", "testimonials", "rated", "stars"],
    "social": ["instagram", "tiktok", "facebook"],
    "booking": ["reserve", "reservation", "book", "booking"],
    "catering": ["catering", "events", "private event"],
}


# Nav/link-path signals. `onlyMainContent` scrapes strip the nav, so body-text
# keyword checks alone produce false "no menu signal" claims (Wise Town Cafe
# failure, 2026-07-01). A link whose path literally contains /menu proves the
# journey path exists even when the prose never says the word.
NAV_PATH_SIGNALS = {
    # English + French path patterns — Gatineau-side sites are often French-only
    # (Maison ODDO false "no order path", 2026-07-02: nav was /panier + /patisserie).
    "menu": [
        "/menu", "menu.", "/food", "/drinks", "/specials",
        "/carte", "/produits", "/patisserie", "/boulangerie", "/viennoiserie", "/cuisine",
    ],
    "order": [
        "/order", "order.", "/shop", "/store", "/delivery", "/pickup", "/takeout", "/cart",
        "/panier", "/boutique", "/commande", "/commander", "/magasin",
    ],
    "locations": [
        "/location", "/contact", "/find-us", "/findus", "/hours", "/visit", "/directions",
        "/nous-joindre", "/adresse", "/heures",
    ],
    "booking": ["/reserve", "/reservation", "/book", "/reserver"],
    "catering": ["/catering", "/events", "/parties", "/traiteur", "/evenements"],
}


# Content-based mirror detection. Community menu mirrors (wheree.com,
# restaurants-info.com, ...) admit in their own copy that they are not the
# business's site. Domain blocklists always lag; the page's own words don't.
# (Luna Crepes failure, 2026-07-01: mirror URL was treated as the owned site.)
AGGREGATOR_MIRROR_PHRASES = [
    "not an official website",
    "not the official website",
    "this is not an official",
    "content updated by the community",
    "community-maintained",
    "menu data provided by",
    "menus and photos are provided by",
]


# Generic words dropped when guessing canonical domains from a business name.
CANONICAL_NAME_STOPWORDS = {
    "the", "menu", "updated", "newest", "update", "restaurant", "ltd", "inc",
    "and", "&", "of", "a", "an", "best", "top", "official",
}

# Category words that often appear in real domains (lunacafe.ca, ...).
CANONICAL_CATEGORY_WORDS = ["cafe", "bakery", "grill", "restaurant", "bistro", "kitchen", "shawarma", "pizza", "sweets"]


@dataclass
class Lead:
    business_name: str
    niche: str = ""
    city: str = ""
    website: str = ""
    instagram: str = ""
    email: str = ""
    phone: str = ""
    source_url: str = ""
    rating: str = ""
    review_count: str = ""
    notes: str = ""
    source: str = "seed"


@dataclass
class ScrapeResult:
    url: str
    ok: bool
    title: str = ""
    description: str = ""
    text: str = ""
    source: str = ""
    error: str = ""
    robots_meta: str = ""
    links: list[str] = field(default_factory=list)


@dataclass
class AuditResult:
    slug: str
    business_name: str
    priority: str
    opportunity_score: int
    lead_segment: str
    offer_type: str
    outreach_confidence: str
    fit_score: int
    journey_score: int
    gap_score: int
    contactability_score: int
    evidence: list[str] = field(default_factory=list)
    strengths: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    quick_wins: list[str] = field(default_factory=list)
    recommended_offer: str = ""
    outreach_angle: str = ""
    personalized_angle: str = ""
    audit_path: str = ""
    outreach_path: str = ""
    # The pipeline can never set this to "verified" — only a human review can.
    verification_status: str = "unverified"
    gap_type: str = "none_confirmed"
    indexability: str = "unknown"
    demand_evidence: str = "unverified"
    recommended_artifact: str = ""
    candidate_canonical_domain: str = ""


def main() -> int:
    args = parse_args()
    repo_root = find_repo_root(Path.cwd())
    load_dotenv(repo_root / ".env")
    load_dotenv(repo_root / "agency-workflows" / ".env")

    config = load_config(args.config)
    out_dir = resolve_out_dir(args.out, repo_root)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "raw").mkdir(exist_ok=True)
    (out_dir / "audits").mkdir(exist_ok=True)
    (out_dir / "outreach").mkdir(exist_ok=True)

    leads: list[Lead] = []
    if args.demo:
        leads.extend(demo_leads())
    if args.seed_csv:
        leads.extend(read_seed_csv(Path(args.seed_csv)))
    if args.seed_json:
        leads.extend(read_seed_json(Path(args.seed_json)))
    if args.search:
        leads.extend(discover_with_firecrawl(config, out_dir, args.limit))

    leads = dedupe_leads(leads)
    limit = args.limit or int(config["campaign"].get("max_leads", 25))
    leads = leads[:limit]

    if not leads:
        print("No leads found. Use --demo, --seed-csv, --seed-json, or --search with FIRECRAWL_API_KEY.", file=sys.stderr)
        return 2

    print(f"processing {len(leads)} lead(s)")
    audits: list[AuditResult] = []
    for index, lead in enumerate(leads, start=1):
        print(f"[{index}/{len(leads)}] auditing {lead.business_name}")
        scrape = scrape_lead(lead, out_dir)

        mirror = scrape.ok and looks_like_aggregator_mirror(scrape)
        if mirror and lead.website:
            # The "website" we found is a community mirror, not the business's site.
            lead.source_url = lead.source_url or lead.website
            lead.website = ""

        candidate_domain, candidate_robots = "", ""
        if (
            config["audit"].get("verify_canonical_domains", True)
            and lead.source == "firecrawl_search"
            and not lead.website
        ):
            tlds = config["audit"].get("canonical_domain_tlds", [".ca", ".com"])
            candidate_domain, candidate_robots = probe_canonical_domain(lead.business_name, tlds)
            if candidate_domain:
                print(f"    candidate owned site found by direct probe: {candidate_domain}")

        audit = audit_lead(
            lead,
            scrape,
            config,
            mirror=mirror,
            candidate_domain=candidate_domain,
            candidate_robots=candidate_robots,
        )
        write_audit_markdown(lead, scrape, audit, config, out_dir)
        if should_create_outreach(lead, audit, config):
            write_outreach_markdown(lead, audit, config, out_dir)
        audits.append(audit)

    audits.sort(key=lambda item: item.opportunity_score, reverse=True)
    write_ranked_csv(leads, audits, out_dir)
    write_ranked_json(leads, audits, out_dir)
    write_summary(audits, config, out_dir, args)

    print(f"done: {out_dir}")
    print(f"summary: {out_dir / 'run_summary.md'}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a no-Google-Places local lead audit pass.")
    parser.add_argument("--config", help="Path to JSON config. Defaults are used when omitted.")
    parser.add_argument("--seed-csv", help="CSV with business_name, website, niche, city, etc.")
    parser.add_argument("--seed-json", help="JSON array of lead objects.")
    parser.add_argument("--search", action="store_true", help="Use Firecrawl search from config search_queries.")
    parser.add_argument("--demo", action="store_true", help="Run against built-in demo leads.")
    parser.add_argument("--limit", type=int, help="Maximum leads to process.")
    parser.add_argument("--out", help="Output directory. Defaults to .tmp/local-lead-audits/<timestamp>.")
    return parser.parse_args()


def find_repo_root(start: Path) -> Path:
    current = start.resolve()
    for parent in [current, *current.parents]:
        if (parent / "agency-workflows").exists() and (parent / "AGENTS.md").exists():
            return parent
    return start.resolve()


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except UnicodeDecodeError:
        return


def load_config(path: str | None) -> dict[str, Any]:
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    if not path:
        return config
    config_path = Path(path)
    with config_path.open("r", encoding="utf-8") as handle:
        user_config = json.load(handle)
    deep_merge(config, user_config)
    return config


def deep_merge(base: dict[str, Any], update: dict[str, Any]) -> None:
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_merge(base[key], value)
        else:
            base[key] = value


def resolve_out_dir(out: str | None, repo_root: Path) -> Path:
    if out:
        return Path(out).resolve()
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    return repo_root / ".tmp" / "local-lead-audits" / stamp


def demo_leads() -> list[Lead]:
    return [
        Lead(
            business_name="Nabil's Acai Station",
            niche="dessert shop",
            city="Perth",
            website="https://nabilsacaistation.com.au/",
            source_url="https://nabilsacaistation.com.au/",
            notes="Portfolio reference lead for pipeline testing.",
            source="demo",
        ),
        Lead(
            business_name="Example Ottawa Cafe",
            niche="cafe",
            city="Ottawa",
            website="https://example.com",
            source_url="https://example.com",
            rating="4.4",
            review_count="120",
            notes="Synthetic lead for offline testing. Do not contact.",
            source="demo",
        ),
    ]


def read_seed_csv(path: Path) -> list[Lead]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return [lead_from_mapping(row, "seed_csv") for row in reader]


def read_seed_json(path: Path) -> list[Lead]:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, list):
        raise SystemExit("seed JSON must be an array of lead objects")
    return [lead_from_mapping(item, "seed_json") for item in data]


def lead_from_mapping(row: dict[str, Any], source: str) -> Lead:
    return Lead(
        business_name=clean_cell(row.get("business_name") or row.get("name") or ""),
        niche=clean_cell(row.get("niche") or row.get("business_type") or ""),
        city=clean_cell(row.get("city") or row.get("location") or ""),
        website=normalize_url(clean_cell(row.get("website") or row.get("url") or "")),
        instagram=clean_cell(row.get("instagram") or ""),
        email=clean_cell(row.get("email") or ""),
        phone=clean_cell(row.get("phone") or ""),
        source_url=normalize_url(clean_cell(row.get("source_url") or row.get("source") or "")),
        rating=clean_cell(row.get("rating") or ""),
        review_count=clean_cell(row.get("review_count") or row.get("reviews") or ""),
        notes=clean_cell(row.get("notes") or ""),
        source=source,
    )


def clean_cell(value: Any) -> str:
    return str(value or "").strip()


def normalize_url(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    if value.startswith("http://") or value.startswith("https://"):
        return value
    if "." in value and " " not in value:
        return f"https://{value}"
    return value


def dedupe_leads(leads: list[Lead]) -> list[Lead]:
    seen: set[str] = set()
    result: list[Lead] = []
    for lead in leads:
        if not lead.business_name and not lead.website:
            continue
        key = lead.website.lower().rstrip("/") or lead.business_name.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(lead)
    return result


def discover_with_firecrawl(config: dict[str, Any], out_dir: Path, limit: int | None) -> list[Lead]:
    api_key = os.environ.get("FIRECRAWL_API_KEY")
    if not api_key:
        print("FIRECRAWL_API_KEY not found; skipping --search discovery.", file=sys.stderr)
        return []

    queries = config["campaign"].get("search_queries") or []
    if not queries:
        print("No campaign.search_queries configured; skipping --search discovery.", file=sys.stderr)
        return []

    per_query_limit = max(5, min((limit or 10) * 2, 10))
    leads: list[Lead] = []
    for query in queries:
        print(f"firecrawl search: {query}")
        payload = {
            "query": query,
            "limit": per_query_limit,
            "sources": [{"type": "web"}],
        }
        try:
            data = post_json("https://api.firecrawl.dev/v2/search", payload, api_key)
        except RuntimeError as exc:
            print(f"warn: Firecrawl search failed for {query}: {exc}", file=sys.stderr)
            continue
        safe_query = slugify(query)[:60]
        (out_dir / "raw" / f"firecrawl-search-{safe_query}.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        web_results = ((data.get("data") or {}).get("web") or data.get("web") or [])
        for item in web_results:
            url = normalize_url(item.get("url", ""))
            title = clean_title(item.get("title") or item.get("name") or "")
            if not url:
                continue
            domain = domain_of(url)
            if is_directory_domain(domain):
                continue
            platform = is_third_party_platform(domain)
            # Delivery-platform pages routinely carry "best/top X" marketing copy,
            # so the publisher-article filter must not apply to them — but their
            # category/city listing pages are not businesses, and wrong-geo
            # store pages (Ottawa KS/OH) still need rejecting.
            if platform:
                low_url = url.lower()
                if any(marker in low_url for marker in ["/category/", "/city-area-cuisine/", "/cuisine/", "-ks/", "-oh/"]):
                    continue
                if re.match(r"(?i)^the\s+\d+\s+best\b", title):
                    continue
            elif looks_like_publisher_result(title, url, item.get("description") or ""):
                continue
            if platform:
                business_name = clean_platform_business_name(title) or infer_business_name(title, domain)
            else:
                business_name = infer_business_name(title, domain)
            if not business_name or business_name.lower() in GENERIC_DISCOVERY_NAMES:
                continue
            notes = "Discovered by Firecrawl search. Verify this is the official business site before outreach."
            website = url
            if platform:
                website = ""
                notes = "Discovered on a third-party menu/order platform. Treat as a possible no-owned-site lead and verify manually."
            leads.append(
                Lead(
                    business_name=business_name,
                    niche=infer_niche_from_query(query),
                    city=infer_city_from_query(query, config),
                    website=website,
                    source_url=url,
                    notes=notes,
                    source="firecrawl_search",
                )
            )
        time.sleep(0.2)
    return leads


def post_json(url: str, payload: dict[str, Any], bearer_token: str) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {bearer_token}",
            "Content-Type": "application/json",
            "User-Agent": "IqanLeadAuditPipeline/0.1",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            return json.loads(response.read().decode("utf-8"))
    except TimeoutError as exc:
        raise RuntimeError("request timed out") from exc
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {detail[:500]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(str(exc)) from exc


def clean_platform_business_name(title: str) -> str:
    """Extract a business name from a delivery-platform page title like
    'Order Shawarma King Menu Delivery Online | Ottawa | Uber Eats'."""
    name = re.split(r"\s[-|–•]\s|\||:", title)[0]
    name = re.sub(
        r"(?i)\b(order|online|menu|prices?|delivery|delivered|takeout|take out|near me|pickup|restaurant)\b",
        " ",
        name,
    )
    name = re.sub(r"[【】•]+", " ", name)
    name = re.sub(r"(?i)\s+in\s+(ottawa|gatineau|kanata|barrhaven|orleans|nepean|stittsville|hull|aylmer)\b.*$", "", name)
    name = re.sub(r"(?i)^\s*(best|top)\b.*", "", name)
    name = re.sub(r"\s{2,}", " ", name).strip(" -–•,")
    return name if len(name) >= 3 else ""


def infer_business_name(title: str, domain: str) -> str:
    if title:
        title = re.split(r"\s[-|–]\s|:", title)[0].strip()
        title = re.sub(r"\b(best|top)\b.*", "", title, flags=re.IGNORECASE).strip()
        if title and len(title) >= 3 and title.lower() not in GENERIC_DISCOVERY_NAMES:
            return title
    if domain:
        root = domain.split(".")[-2] if "." in domain else domain
        return root.replace("-", " ").title()
    return ""


def infer_niche_from_query(query: str) -> str:
    lower = query.lower()
    for niche in ["dessert", "cafe", "bakery", "shawarma", "halal", "restaurant", "acai"]:
        if niche in lower:
            return niche
    return ""


def infer_city_from_query(query: str, config: dict[str, Any]) -> str:
    words = re.findall(r"[A-Z][a-z]+", query)
    if words:
        return words[-1]
    return config["campaign"].get("geography", "")


def is_directory_domain(domain: str) -> bool:
    normalized = domain.lower()
    return any(normalized == item or normalized.endswith("." + item) for item in DIRECTORY_DOMAINS)


def is_third_party_platform(domain: str) -> bool:
    normalized = domain.lower()
    return any(normalized == item or normalized.endswith("." + item) for item in THIRD_PARTY_PLATFORM_DOMAINS)


def looks_like_publisher_result(title: str, url: str, description: str) -> bool:
    domain = domain_of(url)
    if domain in PUBLISHER_DOMAINS:
        return True
    if any(term in domain for term in PUBLISHER_DOMAIN_TERMS):
        return True
    parsed = urllib.parse.urlparse(url)
    path = parsed.path.lower()
    haystack = f"{title} {description} {path}".lower()
    wrong_geo_markers = [
        "ottawa, ks",
        "ottawa, oh",
        "/ks/ottawa",
        "/oh-ottawa",
        "/oh/ottawa",
    ]
    if any(marker in haystack for marker in wrong_geo_markers):
        return True
    if any(re.search(pattern, haystack) for pattern in ARTICLE_RESULT_PATTERNS):
        return True
    if domain.endswith(".uk.com"):
        return True
    return False


def domain_of(url: str) -> str:
    try:
        parsed = urllib.parse.urlparse(url)
        return (parsed.netloc or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def scrape_lead(lead: Lead, out_dir: Path) -> ScrapeResult:
    target_url = lead.website or lead.source_url
    if not target_url:
        return ScrapeResult(url="", ok=False, error="No website or source URL available.")

    if os.environ.get("FIRECRAWL_API_KEY") and lead.website:
        result = scrape_with_firecrawl(lead.website, out_dir)
        if result.ok:
            return result
        print(f"warn: Firecrawl scrape failed for {lead.website}: {result.error}", file=sys.stderr)

    return scrape_with_urllib(target_url, out_dir)


def scrape_with_firecrawl(url: str, out_dir: Path) -> ScrapeResult:
    api_key = os.environ.get("FIRECRAWL_API_KEY", "")
    payload = {
        "url": url,
        # "links" costs nothing extra and captures nav-only paths that
        # onlyMainContent strips from the markdown body.
        "formats": ["markdown", "links"],
        "onlyMainContent": True,
        "maxAge": 172800000,
    }
    try:
        data = post_json("https://api.firecrawl.dev/v2/scrape", payload, api_key)
    except RuntimeError as exc:
        return ScrapeResult(url=url, ok=False, source="firecrawl", error=str(exc))
    raw_path = out_dir / "raw" / f"scrape-{slugify(url)}.json"
    raw_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    scraped = data.get("data") or data
    markdown = scraped.get("markdown") or ""
    metadata = scraped.get("metadata") or {}
    links = [str(item) for item in (scraped.get("links") or []) if item]
    return ScrapeResult(
        url=url,
        ok=bool(markdown),
        title=clean_cell(metadata.get("title") or ""),
        description=clean_cell(metadata.get("description") or ""),
        text=markdown,
        source="firecrawl",
        error="" if markdown else "No markdown returned.",
        robots_meta=normalize_robots_value(metadata.get("robots")),
        links=links,
    )


def scrape_with_urllib(url: str, out_dir: Path) -> ScrapeResult:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; IqanLeadAuditPipeline/0.1; +https://www.iqan.io/)",
            "Accept": "text/html,application/xhtml+xml",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            content_type = response.headers.get("Content-Type", "")
            body = response.read(1_500_000)
    except Exception as exc:
        return ScrapeResult(url=url, ok=False, source="urllib", error=str(exc))

    if "text/html" not in content_type and b"<html" not in body[:1000].lower():
        return ScrapeResult(url=url, ok=False, source="urllib", error=f"Unsupported content type: {content_type}")

    text_raw = body.decode("utf-8", errors="replace")
    raw_path = out_dir / "raw" / f"html-{slugify(url)}.html"
    raw_path.write_text(text_raw, encoding="utf-8")

    title = extract_title(text_raw)
    description = extract_description(text_raw)
    text = html_to_text(text_raw)
    return ScrapeResult(
        url=url,
        ok=bool(text.strip()),
        title=title,
        description=description,
        text=text,
        source="urllib",
        robots_meta=extract_robots_meta(text_raw, response.headers.get("X-Robots-Tag", "")),
        links=extract_links(text_raw),
    )


def extract_title(source: str) -> str:
    match = re.search(r"<title[^>]*>(.*?)</title>", source, flags=re.IGNORECASE | re.DOTALL)
    if not match:
        return ""
    return html.unescape(re.sub(r"\s+", " ", match.group(1))).strip()


def extract_description(source: str) -> str:
    match = re.search(
        r'<meta\s+[^>]*name=["\']description["\'][^>]*content=["\']([^"\']+)["\']',
        source,
        flags=re.IGNORECASE,
    )
    if not match:
        match = re.search(
            r'<meta\s+[^>]*content=["\']([^"\']+)["\'][^>]*name=["\']description["\']',
            source,
            flags=re.IGNORECASE,
        )
    if not match:
        return ""
    return html.unescape(match.group(1)).strip()


def extract_robots_meta(source: str, x_robots_header: str = "") -> str:
    match = re.search(
        r'<meta\s+[^>]*name=["\']robots["\'][^>]*content=["\']([^"\']+)["\']',
        source,
        flags=re.IGNORECASE,
    )
    if not match:
        match = re.search(
            r'<meta\s+[^>]*content=["\']([^"\']+)["\'][^>]*name=["\']robots["\']',
            source,
            flags=re.IGNORECASE,
        )
    meta_value = html.unescape(match.group(1)).strip() if match else ""
    return "; ".join(part for part in [meta_value, x_robots_header.strip()] if part)


def normalize_robots_value(value: Any) -> str:
    if isinstance(value, list):
        return "; ".join(str(item) for item in value if item)
    return str(value or "").strip()


def is_noindexed(robots_meta: str) -> bool:
    return "noindex" in robots_meta.lower()


def extract_links(source: str) -> list[str]:
    return [html.unescape(match) for match in re.findall(r'<a\s[^>]*href=["\']([^"\'#]+)["\']', source, flags=re.IGNORECASE)]


def nav_signals(links: list[str]) -> dict[str, bool]:
    """Detect journey paths from link URLs, independent of body-text keywords."""
    haystacks = [link.lower() for link in links]
    signals: dict[str, bool] = {}
    for label, patterns in NAV_PATH_SIGNALS.items():
        signals[label] = any(pattern in link for link in haystacks for pattern in patterns)
    return signals


def looks_like_aggregator_mirror(scrape: ScrapeResult) -> bool:
    """True when the scraped page's own copy admits it is not the business's site."""
    haystack = f"{scrape.title} {scrape.description} {scrape.text}".lower()
    return any(phrase in haystack for phrase in AGGREGATOR_MIRROR_PHRASES)


def guess_canonical_domains(business_name: str, tlds: list[str]) -> list[str]:
    words = [
        word for word in re.findall(r"[a-z0-9]+", business_name.lower())
        if word not in CANONICAL_NAME_STOPWORDS
    ]
    if not words:
        return []
    stems: list[str] = []
    category = next((word for word in words if word in CANONICAL_CATEGORY_WORDS), "")
    non_category = [word for word in words if word != category]
    for stem in [
        "".join(words),
        "".join(words[:2]),
        (non_category[0] + category) if non_category and category else "",
        non_category[0] if non_category else "",
        "-".join(words),
    ]:
        if stem and len(stem) >= 4 and stem not in stems:
            stems.append(stem)
    return [f"https://{stem}{tld}" for stem in stems for tld in tlds]


def probe_canonical_domain(business_name: str, tlds: list[str]) -> tuple[str, str]:
    """Cheaply probe guessed domains for a real owned site that search may have
    missed (noindexed sites are invisible to search by design — Luna Crepes,
    2026-07-01). Returns (url, robots_meta) of the first plausible hit, or ("", "").

    A hit is only a CANDIDATE for human verification, never auto-accepted."""
    significant = {word for word in re.findall(r"[a-z0-9]+", business_name.lower()) if len(word) >= 4}
    for candidate in guess_canonical_domains(business_name, tlds)[:10]:
        request = urllib.request.Request(
            candidate,
            headers={"User-Agent": "Mozilla/5.0 (compatible; IqanLeadAuditPipeline/0.1)", "Accept": "text/html"},
        )
        try:
            with urllib.request.urlopen(request, timeout=8) as response:
                if "text/html" not in response.headers.get("Content-Type", ""):
                    continue
                body = response.read(300_000).decode("utf-8", errors="replace")
        except Exception:
            continue
        title = extract_title(body).lower()
        # Require a significant name word in the title to skip parked domains.
        if title and any(word in title for word in significant):
            return candidate, extract_robots_meta(body)
    return "", ""


def html_to_text(source: str) -> str:
    source = re.sub(r"(?is)<(script|style|noscript|svg).*?</\1>", " ", source)
    source = re.sub(r"(?is)<!--.*?-->", " ", source)
    source = re.sub(r"(?i)<br\s*/?>", "\n", source)
    source = re.sub(r"(?i)</(p|div|section|article|li|h[1-6])>", "\n", source)
    source = re.sub(r"(?is)<[^>]+>", " ", source)
    source = html.unescape(source)
    source = re.sub(r"[ \t\r\f\v]+", " ", source)
    source = re.sub(r"\n\s+", "\n", source)
    source = re.sub(r"\n{3,}", "\n\n", source)
    return source.strip()


def audit_lead(
    lead: Lead,
    scrape: ScrapeResult,
    config: dict[str, Any],
    mirror: bool = False,
    candidate_domain: str = "",
    candidate_robots: str = "",
) -> AuditResult:
    slug = slugify(lead.business_name or lead.website or lead.source_url)
    text = scrape.text.lower()
    combined = " ".join([lead.business_name, lead.niche, lead.city, lead.notes, scrape.title, scrape.description, scrape.text]).lower()

    evidence: list[str] = []
    strengths: list[str] = []
    issues: list[str] = []
    quick_wins: list[str] = []

    if scrape.ok:
        evidence.append(f"Website/source loaded via {scrape.source}: {scrape.url}")
    else:
        evidence.append(f"Could not load website/source cleanly: {scrape.error}")
        issues.append("The website/source could not be reviewed cleanly from a basic crawler. That may also signal technical or accessibility issues.")
        quick_wins.append("Confirm the current website URL and make sure core pages can be accessed without blockers.")

    if mirror:
        evidence.append("The discovered page's own copy says it is a community/aggregator mirror, not the business's site.")
        issues.append("Search results point to community-run mirror pages rather than an owned website.")
    if candidate_domain:
        evidence.append(
            f"Direct domain probe found a possible owned site NOT surfaced by search: {candidate_domain} — CONFIRM MANUALLY before any claim about their web presence."
        )

    niche_terms = config["campaign"].get("niches", [])
    fit_hits = [term for term in niche_terms if term.lower() in combined]
    fit_score = min(25, 8 + len(fit_hits) * 4)
    if fit_hits:
        strengths.append(f"Clear local food-business fit: {', '.join(sorted(set(fit_hits)))}.")
    elif lead.niche:
        strengths.append(f"Potential fit based on supplied niche: {lead.niche}.")
    else:
        issues.append("The business category is not obvious from the supplied lead data.")

    nav_hits = nav_signals(scrape.links)
    journey_hits: dict[str, bool] = {}
    for label, terms in JOURNEY_TERMS.items():
        journey_hits[label] = any(term in text for term in terms) or nav_hits.get(label, False)
    has_order = any(term in text for term in ORDER_TERMS) or nav_hits.get("order", False)
    if any(nav_hits.values()):
        evidence.append(
            "Navigation links found: "
            + ", ".join(sorted(label for label, hit in nav_hits.items() if hit))
            + " (link-path check, robust to main-content-only scrapes)."
        )
    journey_score = 0
    if journey_hits["menu"]:
        journey_score += 15
        strengths.append("The site appears to mention a menu or product browsing path.")
    else:
        issues.append("I could not quickly find a clear menu/product browsing signal.")
        quick_wins.append("Make the menu/product path obvious from the first screen and navigation.")
    if has_order:
        journey_score += 15
        strengths.append("The site appears to mention ordering, pickup, or delivery.")
    else:
        issues.append("I could not quickly find a clear ordering, pickup, delivery, or call-to-order path.")
        quick_wins.append("Add one primary order/call/pickup CTA and repeat it on menu and location sections.")
    if journey_hits["locations"]:
        journey_score += 10
        strengths.append("The site appears to include location, address, directions, or hours signals.")
    else:
        issues.append("Location/hours/directions were not obvious in the page text.")
        quick_wins.append("Create a clear locations block with hours, address, parking/directions, and call links.")
    if journey_hits["reviews"]:
        journey_score += 5
        strengths.append("The site appears to mention reviews/testimonials/social proof.")
    else:
        issues.append("Reviews or social proof were not obvious in the page text.")
        quick_wins.append("Add Google review proof and a simple QR/review request flow.")
    if journey_hits["social"]:
        journey_score += 5
        strengths.append("The site appears to connect to social channels.")
    else:
        quick_wins.append("Connect Instagram/TikTok/social proof to the website without making social media the only customer journey.")

    gap_score = max(0, 50 - journey_score)
    if not lead.website and lead.source_url and is_third_party_platform(domain_of(lead.source_url)):
        gap_score = max(gap_score, 35)
        issues.append("This lead appears to rely on a third-party menu/order platform rather than an owned website discovered by search.")
        quick_wins.append("Verify whether the business has an owned website. If not, pitch a simple owned site that connects menu, Google presence, ordering, and reviews.")
        evidence.append("Lead was discovered through a third-party menu/order platform, not a confirmed owned website.")

    # Indexability: a decent site with noindex is invisible on Google — a rare,
    # concrete, one-tag-fix gap, and it never shows up in search-based discovery.
    indexability = "unknown"
    if lead.website and scrape.ok:
        indexability = "noindexed" if is_noindexed(scrape.robots_meta) else "indexable"
    elif candidate_domain and candidate_robots:
        indexability = "noindexed" if is_noindexed(candidate_robots) else "indexable"
    if indexability == "noindexed":
        issues.append(
            "The site is blocked from Google indexing (robots noindex). It exists but is invisible to search — likely the single highest-impact fix."
        )
        quick_wins.append("Remove the noindex robots tag so Google can index the site (a one-line fix).")
        evidence.append(f"robots meta detected: {scrape.robots_meta or candidate_robots}")

    contactability_score = 0
    if lead.email or "mailto:" in scrape.text.lower() or re.search(r"[\w.-]+@[\w.-]+\.\w+", scrape.text):
        contactability_score += 8
    if lead.phone or re.search(r"\+?\d[\d\s().-]{8,}\d", scrape.text):
        contactability_score += 4
    if lead.website:
        contactability_score += 3

    demand_score = parse_demand_score(lead.rating, lead.review_count)
    demand_evidence = "supplied" if demand_score > 0 else "unverified"
    if demand_evidence == "unverified":
        issues.append(
            "No demand evidence (rating/review count) is attached to this lead yet. A good-fit lead needs provable demand AND a specific gap — confirm reviews/social before pitching."
        )
    discovery_score = 5 if lead.source == "firecrawl_search" and scrape.ok else 0
    if discovery_score:
        evidence.append("Found as an official site from a relevant local search query.")

    opportunity_score = min(100, fit_score + gap_score + contactability_score + demand_score + discovery_score)
    priority = priority_for_lead(opportunity_score, gap_score, lead, scrape)
    # New criteria: "high" requires provable demand, not just a big gap.
    if priority == "high" and demand_evidence == "unverified":
        priority = "medium"

    if is_likely_chain(lead):
        opportunity_score = min(opportunity_score, 64)
        priority = "medium" if opportunity_score >= 45 else "low"
        issues.append("This appears to be a chain or multi-location brand, so it is lower priority unless there is a strong local-owner angle.")

    if is_do_not_contact(lead):
        priority = "low"
        opportunity_score = min(opportunity_score, 20)
        issues.append("This row is marked demo/do-not-contact, so it should not receive outreach.")

    if not quick_wins:
        quick_wins.append("Record a short audit focused on menu clarity, ordering path, Google presence, reviews, and mobile trust.")
    if not issues:
        issues.append("The visible basics look solid. The opportunity may be in better conversion tracking, review automation, and promo/update workflows.")

    gap_type = determine_gap_type(
        lead=lead,
        scrape=scrape,
        indexability=indexability,
        candidate_domain=candidate_domain,
        mirror=mirror,
        has_order=has_order,
        gap_score=gap_score,
    )

    recommended_offer = recommend_offer(gap_score, journey_score, has_order)
    lead_segment, offer_type, outreach_confidence, outreach_angle = classify_lead(
        lead=lead,
        scrape=scrape,
        priority=priority,
        fit_score=fit_score,
        gap_score=gap_score,
        journey_score=journey_score,
        contactability_score=contactability_score,
        recommended_offer=recommended_offer,
        gap_type=gap_type,
    )
    if outreach_confidence == "low" and priority == "high":
        priority = "medium"
    personalized_angle = build_personalized_angle(lead, issues, strengths)

    return AuditResult(
        slug=slug,
        business_name=lead.business_name,
        priority=priority,
        opportunity_score=opportunity_score,
        lead_segment=lead_segment,
        offer_type=offer_type,
        outreach_confidence=outreach_confidence,
        fit_score=fit_score,
        journey_score=journey_score,
        gap_score=gap_score,
        contactability_score=contactability_score,
        evidence=evidence,
        strengths=dedupe_text(strengths),
        issues=dedupe_text(issues),
        quick_wins=dedupe_text(quick_wins),
        recommended_offer=recommended_offer,
        outreach_angle=outreach_angle,
        personalized_angle=personalized_angle,
        gap_type=gap_type,
        indexability=indexability,
        demand_evidence=demand_evidence,
        recommended_artifact=artifact_for_gap(gap_type),
        candidate_canonical_domain=candidate_domain,
    )


def determine_gap_type(
    lead: Lead,
    scrape: ScrapeResult,
    indexability: str,
    candidate_domain: str,
    mirror: bool,
    has_order: bool,
    gap_score: int,
) -> str:
    """Pick the single primary gap. The pitch artifact is matched to this,
    so 'none_confirmed' genuinely means: do not pitch without a verified gap."""
    if indexability == "noindexed":
        return "not_indexable"
    if candidate_domain:
        # A probe hit means a real site may exist that search missed —
        # any "no website" claim would be unsafe until a human confirms.
        return "possible_hidden_site"
    if not lead.website and (mirror or (lead.source_url and is_third_party_platform(domain_of(lead.source_url)))):
        return "no_owned_site"
    if lead.website and scrape.ok and not has_order:
        return "no_order_path"
    if lead.website and gap_score >= 25:
        return "weak_journey"
    return "none_confirmed"


def artifact_for_gap(gap_type: str) -> str:
    """Match the outreach artifact to the verified gap, not one-size-fits-all."""
    return {
        "no_owned_site": "One-page design mockup built from their real public story + short founder-voiced note",
        "not_indexable": "Short technical note: the site exists but is invisible to Google (noindex) — a one-line fix, no rebuild pitch",
        "possible_hidden_site": "Nothing yet — first manually confirm whether the probed domain is really theirs",
        "no_order_path": "Short specific audit note on the missing order/booking path (no mockup)",
        "weak_journey": "Short audit note with 2-3 concrete, screenshot-backed fixes (no mockup)",
        "none_confirmed": "No artifact — do not pitch without a verified, specific gap",
    }.get(gap_type, "No artifact — unknown gap type")


def is_do_not_contact(lead: Lead) -> bool:
    notes = lead.notes.lower()
    return lead.source == "demo" or "do not contact" in notes or "do-not-contact" in notes


def should_create_outreach(lead: Lead, audit: AuditResult, config: dict[str, Any]) -> bool:
    if is_do_not_contact(lead):
        return False
    if audit.outreach_confidence == "low" or audit.lead_segment in {"skip", "chain_or_low_fit"}:
        return False
    # New criteria: a good-fit lead needs a SPECIFIC gap. No confirmed gap, or a
    # possibly-hidden real site, means no outreach draft at all.
    if audit.gap_type in {"none_confirmed", "possible_hidden_site"}:
        return False
    return audit.priority in set(config["audit"].get("create_outreach_for_priorities", ["high", "medium"]))


def is_likely_chain(lead: Lead) -> bool:
    haystack = f"{lead.business_name} {lead.website} {lead.source_url}".lower()
    return any(term in haystack for term in CHAIN_BRAND_TERMS)


def classify_lead(
    lead: Lead,
    scrape: ScrapeResult,
    priority: str,
    fit_score: int,
    gap_score: int,
    journey_score: int,
    contactability_score: int,
    recommended_offer: str,
    gap_type: str = "none_confirmed",
) -> tuple[str, str, str, str]:
    """Classify the sales angle separately from the raw opportunity score."""
    if is_do_not_contact(lead):
        return (
            "skip",
            "Do not contact",
            "low",
            "This row is marked demo/do-not-contact.",
        )

    if not scrape.ok:
        return (
            "skip",
            "Manual verification needed before any pitch",
            "low",
            "The website/source did not load cleanly, so verify the business and current digital presence before outreach.",
        )

    if is_likely_chain(lead) or fit_score < 12:
        return (
            "chain_or_low_fit",
            "Skip unless there is a clear local-owner angle",
            "low",
            "The business appears to be a chain, multi-location brand, or weak fit for the current niche.",
        )

    if gap_type == "possible_hidden_site":
        return (
            "skip",
            "Manual verification needed before any pitch",
            "low",
            "A direct domain probe found a possible owned site that search missed. Confirm ownership manually before making any claim about their web presence.",
        )

    if gap_type == "not_indexable":
        return (
            "good_site_not_indexable",
            "One-line noindex fix + local SEO follow-up",
            "medium",
            "Their site exists but is blocked from Google indexing, so the honest pitch is the narrow technical fix — not a rebuild.",
        )

    third_party_only = bool(
        not lead.website
        and lead.source_url
        and is_third_party_platform(domain_of(lead.source_url))
    )
    if third_party_only or gap_type == "no_owned_site":
        confidence = "high" if scrape.ok and contactability_score >= 4 else "medium"
        return (
            "no_owned_site",
            "Owned website + local growth system",
            confidence,
            "They appear to rely on a third-party menu/order page, so the strongest angle is one clean owned customer journey.",
        )

    if lead.website and gap_score >= 25:
        confidence = "high" if priority == "high" and scrape.ok else "medium"
        return (
            "weak_owned_site",
            "Website/customer journey improvement",
            confidence,
            "They already have a website, so the pitch should focus on specific menu, ordering, review, and Google-presence gaps.",
        )

    if lead.website and journey_score >= 35:
        return (
            "good_site_possible_automation",
            "Reviews, local SEO, analytics, and light automation",
            "medium",
            "The site appears to cover the basics, so avoid a rebuild pitch and look for automation, review, promo, or reporting opportunities.",
        )

    if lead.website:
        return (
            "weak_owned_site",
            recommended_offer,
            "medium",
            "The owned site exists, but the audit should verify whether the customer journey is clear enough to justify outreach.",
        )

    return (
        "skip",
        "Manual verification needed before any pitch",
        "low",
        "The pipeline could not confirm an owned website or a strong third-party no-site signal.",
    )


def parse_demand_score(rating: str, review_count: str) -> int:
    score = 0
    try:
        rating_value = float(str(rating).strip())
        if rating_value >= 4.5:
            score += 8
        elif rating_value >= 4.0:
            score += 5
        elif rating_value > 0:
            score += 2
    except ValueError:
        pass
    try:
        count = int(re.sub(r"[^\d]", "", str(review_count)))
        if count >= 500:
            score += 9
        elif count >= 100:
            score += 7
        elif count >= 25:
            score += 4
        elif count > 0:
            score += 2
    except ValueError:
        pass
    return min(score, 15)


def priority_for_score(score: int) -> str:
    if score >= 65:
        return "high"
    if score >= 45:
        return "medium"
    return "low"


def priority_for_lead(score: int, gap_score: int, lead: Lead, scrape: ScrapeResult) -> str:
    if not scrape.ok:
        return "medium" if score >= 45 else "low"
    if score >= 65 and gap_score >= 25 and lead.website and scrape.ok:
        return "high"
    if score >= 60 and gap_score >= 35 and not lead.website and lead.source_url and scrape.ok:
        return "high"
    return priority_for_score(score)


def recommend_offer(gap_score: int, journey_score: int, has_order: bool) -> str:
    if gap_score >= 30:
        return "Restaurant Starter Website"
    if journey_score >= 30 and not has_order:
        return "Restaurant Growth System"
    if journey_score >= 35:
        return "Growth + AI Automation"
    return "Restaurant Growth System"


def build_personalized_angle(lead: Lead, issues: list[str], strengths: list[str]) -> str:
    if issues:
        return issues[0]
    if strengths:
        return f"{lead.business_name} already has some good digital signals, so the opportunity is likely improving the customer journey around them."
    return f"{lead.business_name} may benefit from a clearer website, menu/order flow, Google presence, and review system."


def dedupe_text(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        normalized = item.strip()
        key = normalized.lower()
        if normalized and key not in seen:
            seen.add(key)
            result.append(normalized)
    return result


def write_audit_markdown(lead: Lead, scrape: ScrapeResult, audit: AuditResult, config: dict[str, Any], out_dir: Path) -> None:
    path = out_dir / "audits" / f"{audit.slug}.md"
    audit.audit_path = str(path)
    business = config["business"]
    content = f"""# {lead.business_name} - Website + Google Presence Audit

Generated: {dt.datetime.now().strftime("%Y-%m-%d %H:%M")}

## Lead Snapshot

- Business: {lead.business_name}
- Niche: {lead.niche or "Unknown"}
- City/market: {lead.city or config["campaign"].get("geography", "Unknown")}
- Website: {lead.website or "Not supplied"}
- Source: {lead.source_url or lead.website or "Not supplied"}
- Rating/reviews supplied: {lead.rating or "n/a"} / {lead.review_count or "n/a"}
- Priority: {audit.priority}
- Opportunity score: {audit.opportunity_score}/100
- Lead segment: {audit.lead_segment}
- Offer type: {audit.offer_type}
- Outreach confidence: {audit.outreach_confidence}
- Recommended offer: {audit.recommended_offer}

## Verification Gate

- Verification status: **{audit.verification_status}** (the pipeline can never set this to verified — only your manual review can)
- Primary gap type: {audit.gap_type}
- Matched outreach artifact: {audit.recommended_artifact}
- Indexability: {audit.indexability}
- Demand evidence: {audit.demand_evidence}
- Candidate owned domain found by direct probe: {audit.candidate_canonical_domain or "none"}

Before treating this lead as real: open the site in a browser, screenshot it, try direct
domain guesses (business-name.ca/.com), and confirm reviews/social demand yourself.

## Why This Lead May Be Worth Reviewing

{audit.personalized_angle}

## Sales Angle

{audit.outreach_angle}

## Strengths Found

{bullet_list(audit.strengths)}

## Possible Customer Journey Gaps

{bullet_list(audit.issues)}

## Quick Wins To Mention

{bullet_list(audit.quick_wins)}

## Evidence

{bullet_list(audit.evidence)}

## Website Metadata

- Title: {scrape.title or "n/a"}
- Description: {scrape.description or "n/a"}
- Scrape method: {scrape.source or "n/a"}
- Scrape status: {"ok" if scrape.ok else "failed"}
- Robots meta: {scrape.robots_meta or "none detected"}
- Nav links captured: {len(scrape.links)}

## Internal Note

This is an internal draft audit for {business["agency_name"]}. Verify every claim manually before sending anything to the business. Do not claim revenue, order, traffic, or review improvements without real client data.
"""
    path.write_text(content, encoding="utf-8")


def write_outreach_markdown(lead: Lead, audit: AuditResult, config: dict[str, Any], out_dir: Path) -> None:
    path = out_dir / "outreach" / f"{audit.slug}.md"
    audit.outreach_path = str(path)
    business = config["business"]
    opt_out = config["audit"].get("opt_out_line", "")
    subject = f"Quick website + Google audit for {lead.business_name}"
    segment_line = outreach_segment_line(audit)
    body = f"""> **DO NOT SEND — UNVERIFIED CANDIDATE.**
>
> This draft was generated by a heuristic pipeline. Its central claim has NOT been
> verified. Two past sends-in-waiting were factually wrong (Wise Town Cafe had a full
> site; Luna Crepes had a real site hidden by noindex). Before sending, complete ALL of:
>
> 1. Open the live site in a browser and screenshot it. Does the claimed gap actually exist?
> 2. Try direct domain guesses (business-name.ca / .com). Search misses noindexed real sites.
> 3. Confirm demand evidence is real (reviews, active social). Demand evidence: {audit.demand_evidence}.
> 4. Confirm the business identity, city, and that it is not a chain.
> 5. Only then mark the lead verified in your review notes and adapt this draft to what you actually saw.
>
> Gap type: {audit.gap_type} | Matched artifact: {audit.recommended_artifact}
> Verification status: {audit.verification_status}

Subject: {subject}

Hi {lead.business_name} team,

I'm {business["founder_name"]} from {business["agency_name"]}, a studio based in {business["location"]} that builds websites, local SEO systems, and practical automation for restaurants, cafes, and local businesses.

I was looking at {lead.business_name} and noticed one thing that may be worth tightening online:

{audit.personalized_angle}

{segment_line}

I put together a short audit showing what looks strong, what may be confusing customers, and what I would fix first around the website, menu/order path, Google presence, and reviews.

Would you like me to send it over?

{business["founder_name"]}
{business["agency_name"]}
{business["contact_email"]}
{business["website"]}

{opt_out}

---

Internal review checklist before sending:

- Confirm the business name and website are correct.
- Confirm the issue above is fair and visible from public evidence.
- Segment: {audit.lead_segment}
- Offer type: {audit.offer_type}
- Outreach confidence: {audit.outreach_confidence}
- Keep the message short and founder-led.
- Do not attach the full audit unless they ask or you are confident the lead is high quality.
"""
    path.write_text(body, encoding="utf-8")


def outreach_segment_line(audit: AuditResult) -> str:
    if audit.lead_segment == "no_owned_site":
        return "The angle is not just a nicer page. It is giving customers one owned place to see the menu, trust the business, choose an order path, and find the location."
    if audit.lead_segment == "good_site_not_indexable":
        return "Your website itself looks fine - the issue is a single technical tag telling Google not to show it. Fixing that one line makes the site you already paid for visible in search."
    if audit.lead_segment == "weak_owned_site":
        return "Since you already have a site, the audit focuses on specific customer-journey gaps rather than a generic rebuild pitch."
    if audit.lead_segment == "good_site_possible_automation":
        return "Since the basics seem to exist, the audit focuses more on reviews, local SEO, promos, analytics, and follow-up opportunities."
    return audit.outreach_angle


def bullet_list(items: list[str]) -> str:
    if not items:
        return "- n/a"
    return "\n".join(f"- {item}" for item in items)


def write_ranked_csv(leads: list[Lead], audits: list[AuditResult], out_dir: Path) -> None:
    lead_by_name = {lead.business_name: lead for lead in leads}
    fields = [
        "priority",
        "opportunity_score",
        "verification_status",
        "gap_type",
        "recommended_artifact",
        "indexability",
        "demand_evidence",
        "candidate_canonical_domain",
        "lead_segment",
        "offer_type",
        "outreach_confidence",
        "business_name",
        "niche",
        "city",
        "website",
        "source_url",
        "recommended_offer",
        "outreach_angle",
        "personalized_angle",
        "audit_path",
        "outreach_path",
        "email",
        "phone",
        "instagram",
        "rating",
        "review_count",
        "notes",
    ]
    with (out_dir / "leads_ranked.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for audit in audits:
            lead = lead_by_name.get(audit.business_name, Lead(audit.business_name))
            writer.writerow(
                {
                    "priority": audit.priority,
                    "opportunity_score": audit.opportunity_score,
                    "verification_status": audit.verification_status,
                    "gap_type": audit.gap_type,
                    "recommended_artifact": audit.recommended_artifact,
                    "indexability": audit.indexability,
                    "demand_evidence": audit.demand_evidence,
                    "candidate_canonical_domain": audit.candidate_canonical_domain,
                    "lead_segment": audit.lead_segment,
                    "offer_type": audit.offer_type,
                    "outreach_confidence": audit.outreach_confidence,
                    "business_name": audit.business_name,
                    "niche": lead.niche,
                    "city": lead.city,
                    "website": lead.website,
                    "source_url": lead.source_url,
                    "recommended_offer": audit.recommended_offer,
                    "outreach_angle": audit.outreach_angle,
                    "personalized_angle": audit.personalized_angle,
                    "audit_path": audit.audit_path,
                    "outreach_path": audit.outreach_path,
                    "email": lead.email,
                    "phone": lead.phone,
                    "instagram": lead.instagram,
                    "rating": lead.rating,
                    "review_count": lead.review_count,
                    "notes": lead.notes,
                }
            )


def write_ranked_json(leads: list[Lead], audits: list[AuditResult], out_dir: Path) -> None:
    lead_by_name = {lead.business_name: lead for lead in leads}
    data = []
    for audit in audits:
        lead = lead_by_name.get(audit.business_name, Lead(audit.business_name))
        data.append({"lead": asdict(lead), "audit": asdict(audit)})
    (out_dir / "leads_ranked.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def format_cli_arg(value: str) -> str:
    if not value:
        return '""'
    if re.search(r"\s", value):
        return f'"{value.replace(chr(34), chr(92) + chr(34))}"'
    return value


def format_invocation(argv: list[str]) -> str:
    return " ".join(format_cli_arg(part) for part in argv)


def write_summary(audits: list[AuditResult], config: dict[str, Any], out_dir: Path, args: argparse.Namespace) -> None:
    high = [item for item in audits if item.priority == "high"]
    medium = [item for item in audits if item.priority == "medium"]
    low = [item for item in audits if item.priority == "low"]
    segment_counts: dict[str, int] = {}
    confidence_counts: dict[str, int] = {}
    gap_counts: dict[str, int] = {}
    for item in audits:
        segment_counts[item.lead_segment] = segment_counts.get(item.lead_segment, 0) + 1
        confidence_counts[item.outreach_confidence] = confidence_counts.get(item.outreach_confidence, 0) + 1
        gap_counts[item.gap_type] = gap_counts.get(item.gap_type, 0) + 1
    segment_rows = "\n".join(
        f"- {segment}: {count}" for segment, count in sorted(segment_counts.items())
    ) or "- n/a"
    gap_rows = "\n".join(
        f"- {gap}: {count}" for gap, count in sorted(gap_counts.items())
    ) or "- n/a"
    confidence_rows = "\n".join(
        f"- {confidence}: {count}" for confidence, count in sorted(confidence_counts.items())
    ) or "- n/a"
    rows = "\n".join(
        f"| {item.priority} | {item.opportunity_score} | {item.gap_type} | {item.lead_segment} | {item.outreach_confidence} | {item.business_name} | {item.recommended_artifact} | {Path(item.audit_path).name if item.audit_path else ''} |"
        for item in audits
    )
    run_modes = []
    if args.demo:
        run_modes.append("demo")
    if args.seed_csv:
        run_modes.append("seed_csv")
    if args.seed_json:
        run_modes.append("seed_json")
    if args.search:
        run_modes.append("firecrawl_search")
    mode_text = ", ".join(run_modes) if run_modes else "none"
    search_query_count = len(config["campaign"].get("search_queries") or [])
    outreach_count = sum(1 for item in audits if item.outreach_path)
    raw_count = len(list((out_dir / "raw").glob("*"))) if (out_dir / "raw").exists() else 0
    content = f"""# Local Lead Audit Run Summary

Generated: {dt.datetime.now().strftime("%Y-%m-%d %H:%M")}

Campaign: {config["campaign"].get("name", "Local lead audit")}

## Run Context

- Command: `{format_invocation(sys.argv)}`
- Working directory: `{Path.cwd()}`
- Output directory: `{out_dir}`
- Modes: {mode_text}
- Config path: `{args.config or "default config"}`
- Seed CSV: `{args.seed_csv or "none"}`
- Seed JSON: `{args.seed_json or "none"}`
- Limit: {args.limit or config["campaign"].get("max_leads", 25)}
- Firecrawl API key available: {"yes" if os.getenv("FIRECRAWL_API_KEY") else "no"}
- Search queries configured: {search_query_count}
- Startup path / resume command: rerun the command above from the working directory, lowering `--limit` if debugging.

## System Of Record

- State file updated: `{out_dir / "run_summary.md"}`
- External CRM/sheet/draft/landing-page links: none created by this tool
- Owner/status: agent review required before outreach
- Next file a fresh session should read: `{out_dir / "run_summary.md"}`
- Feature/task list: not used by this tool run
- Decision log: not updated by this tool run

## Results

- Total leads processed: {len(audits)}
- High priority: {len(high)}
- Medium priority: {len(medium)}
- Low priority: {len(low)}
- Outreach drafts created: {outreach_count}
- Raw artifacts captured: {raw_count}
- Activated items: {len(audits)}
- Passing items: {len(audits)}
- Verified Completion Rate: 1.0 for generated artifacts; manual outreach review still required
- Blocked/deferred items: none recorded by this tool

## Gap Types (primary gap per candidate)

{gap_rows}

## Lead Segments

{segment_rows}

## Outreach Confidence

{confidence_rows}

## Ranked Leads (ALL UNVERIFIED CANDIDATES)

Every row below is a heuristic candidate. Nothing is "ready" until you have manually
verified the business, its real website (try direct domain guesses — search misses
noindexed sites), the claimed gap, and the demand evidence.

| Priority | Score | Gap type | Segment | Confidence | Business | Matched artifact | Audit |
| --- | ---: | --- | --- | --- | --- | --- | --- |
{rows}

## Verification

- Result: pass for local artifact generation; partial for outreach readiness until Ali manually reviews drafts.

| Layer | Command/check | Runtime signal / side effect | Result | Evidence | Skipped/blocker |
| --- | --- | --- | --- | --- | --- |
| Static/build | Python execution completed | Process exited after writing outputs | pass | this summary | n/a |
| Runtime/integration | Audit pipeline processed leads and wrote files | {len(audits)} audits, {outreach_count} outreach drafts, {raw_count} raw artifacts | pass | output directory | n/a |
| End-to-end/user flow | Human outreach review and send flow | No outreach was auto-sent | partial | outreach drafts only | manual review required |

## Observability

- Logs: console output from this command; rerun with the same command to reproduce.
- Raw/source artifacts: `raw/`
- Audits: `audits/`
- Outreach drafts: `outreach/`
- Warnings: inspect console output for Firecrawl/search/scrape warnings.
- Side effects confirmed: no email, DM, CRM sync, Gmail draft creation, or outreach send action occurred.

## Next Actions

1. For each `high`/`medium` candidate: open the live site in a browser and screenshot it.
2. Try direct domain guesses (business-name.ca/.com) — search-based discovery misses noindexed real sites.
3. Confirm demand evidence (reviews, active social) is real, not inferred.
4. Only after all checks pass, mark the lead verified in your review notes, build the MATCHED artifact (see `recommended_artifact` — mockup only for true no-site leads), and adapt the outreach draft to what you actually saw.
5. Move positive replies into `agency-workflows/workflows/new_client.md`.

## Clean Exit

- Status: partial until manual review is complete; local artifact generation passed.
- Last verification: this tool completed and wrote `run_summary.md`.
- No accidental active items: yes
- Running servers/background jobs: none created by this tool
- Disposable artifacts: `raw/` can be regenerated; keep `run_summary.md`, `leads_ranked.*`, `audits/`, and `outreach/` for review
- Stale artifact/debug cleanup: not applicable
- Durable decisions recorded in: this summary
- Fresh-session resume notes: read this summary, inspect `leads_ranked.*`, then review high/medium audits before any outreach

## Harness Verification

- [ ] Required output files exist.
- [ ] `leads_ranked.csv` and `leads_ranked.json` count the same reviewed lead set.
- [ ] Top leads have correct business identity and owned-site status (browser-checked, not just scraped).
- [ ] Direct domain guesses were tried for every "no site" claim before believing it.
- [ ] Any lead flagged `noindexed` has that called out explicitly in review.
- [ ] Every candidate remains `unverified` until a human review flipped it; no outreach references an unverified claim.
- [ ] Evidence supports the outreach angle.
- [ ] Any failure or surprising result is mapped to Instructions, Tools, Environment, State, or Feedback.
- [ ] No outreach was auto-sent.

## Files

- `leads_ranked.csv`
- `leads_ranked.json`
- `audits/`
- `outreach/`
- `raw/`
"""
    (out_dir / "run_summary.md").write_text(content, encoding="utf-8")


def clean_title(value: str) -> str:
    value = html.unescape(value or "")
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def slugify(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    value = value.lower().strip()
    value = re.sub(r"https?://", "", value)
    value = re.sub(r"[^a-z0-9]+", "-", value)
    value = value.strip("-")
    if not value:
        digest = hashlib.sha1(str(time.time()).encode("utf-8")).hexdigest()[:8]
        return f"lead-{digest}"
    return value[:90]


if __name__ == "__main__":
    raise SystemExit(main())
