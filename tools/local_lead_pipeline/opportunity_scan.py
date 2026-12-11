"""Opportunity scan: find the AI gap, missing feature or site defect worth offering each business.

Command (run from web-clients/, Python 3.10):
    scan --run DIR --as-of YYYY-MM-DD [--max-pages 6] [--no-fetch] [--force]

Reads a router run folder (see ../../workflows/outreach_router.md, step 4b):
    seed.csv                 businesses (from `outreach_router.py find`)
    raw/apify_places.json    Google profile: reviews with owner replies, hours, booking links
    raw/enrichment.json      optional: PageSpeed mobile score (from `outreach_router.py enrich`)
Writes:
    raw/site_scan.json       what the site fetch saw (cached; --force refetches)
    raw/opportunities.json   findings per business, ranked; `outreach_router.py prepare` merges it
    OPPORTUNITIES.md         the same, for a person to read

Every finding carries a `confidence`:
    observed    the tool saw it directly: review text, an owner-reply count, an HTTP error, a missing
                https redirect. Still re-checked by the agent before it goes in a message.
    hypothesis  an ABSENCE in the raw HTML (no booking widget, no chat). JavaScript sites hide these
                from a plain fetch, so the agent must confirm it in a real browser or drop it.

Plain HTTP only (stdlib), no paid APIs, no form submissions, no fake inquiries. It sends nothing.
Exit 0 = ok, 2 = bad input/state (message says what to fix).
"""
from __future__ import annotations

import argparse
import datetime as dt
import html as htmllib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import outreach_router as orr  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36 iqan-opportunity-scan"
MAX_BYTES = 1_500_000
MAX_LINK_CHECKS = 25
BLOCKED_STATUSES = {401, 403, 405, 406, 429, 999}  # bot walls, not broken pages

# --------------------------------------------------------------- signal vocab

BOOKING_PROVIDERS = {
    "Jane App": r"janeapp\.com", "Fresha": r"fresha\.com", "Vagaro": r"vagaro\.com", "Booksy": r"booksy\.com",
    "Square Appointments": r"squareup\.com/appointments|square\.site/book|app\.squareup\.com/appointments",
    "Mindbody": r"mindbodyonline\.com|healcode\.com", "Acuity": r"acuityscheduling\.com|as\.me/",
    "Calendly": r"calendly\.com", "GlossGenius": r"glossgenius\.com", "Boulevard": r"joinblvd\.com|blvd\.co",
    "Schedulicity": r"schedulicity\.com", "Setmore": r"setmore\.com", "SimplyBook": r"simplybook\.(me|it)",
    "Cliniko": r"cliniko\.com", "Ocean": r"cognisantmd\.com|ocean\.cognisantmd", "Noterro": r"noterro\.com",
    "Owl Practice": r"owlpractice\.(ca|com)", "Zocdoc": r"zocdoc\.com", "Phorest": r"phorest\.com",
    "Timely": r"gettimely\.com|bookings\.gettimely", "SalonBiz": r"salonbiz\.com", "Meevo": r"meevo\.com",
    "Rosy": r"rosysalonsoftware\.com", "Zenoti": r"zenoti\.com", "Wix Bookings": r"/book-online|wixbookings",
    "ClinicSense": r"clinicsense\.com", "Practice Better": r"practicebetter\.io", "Dentrix/Weave": r"getweave\.com",
    "NexHealth": r"nexhealth\.com", "LocalMed": r"localmed\.com", "Embodia": r"embodiaapp\.com",
}
CHAT_WIDGETS = {
    "Intercom": r"widget\.intercom\.io|intercomcdn", "Tawk.to": r"embed\.tawk\.to", "Drift": r"js\.driftt\.com",
    "Tidio": r"code\.tidio\.co", "Crisp": r"client\.crisp\.chat", "LiveChat": r"cdn\.livechatinc\.com",
    "Zendesk": r"static\.zdassets\.com", "HubSpot chat": r"js\.usemessages\.com|hs-scripts\.com",
    "Podium": r"connect\.podium\.com", "Birdeye": r"birdeye\.com/embed", "Weave text": r"getweave\.com/.*widget",
    "Facebook chat": r"connect\.facebook\.net/.*customerchat", "Chatbase": r"chatbase\.co", "Voiceflow": r"voiceflow\.com",
    "GoHighLevel chat": r"leadconnectorhq\.com|msgsndr\.com", "Wix chat": r"wix-chat|chat\.wix",
}
BOOK_WORDS = re.compile(r"\b(book (now|online|an appointment|your)|schedule (online|an appointment|now)|request an appointment|make an appointment)\b", re.I)
CALL_TO_BOOK = re.compile(r"\b(call (us )?(to|for) (book|schedule|make an appointment|an appointment)|to book,? (please )?call|bookings? (are )?by phone|phone (us )?to book)\b", re.I)
FORM_PDF = re.compile(r"(intake|registration|consent|health.?history|questionnaire|new.?(patient|client)|\bforms?\b)", re.I)
NOT_FORM_PDF = re.compile(r"brochure|menu|price.?list|newsletter|flyer|catalog", re.I)
# Low-star reviews about conduct are a reputation problem, not a tooling gap: no review-reply pitch there.
SENSITIVE = re.compile(r"racis|discriminat|harass|assault|unsafe|police|lawsuit|abus|inappropriate(ly)? touch", re.I)
PLACEHOLDER_TEXT = re.compile(r"\b(lorem ipsum|your business name|coming soon|site under construction|sample page|hello world!)", re.I)
COPYRIGHT = re.compile(r"(?:©|&copy;|copyright)\s*(?:\d{4}\s*[-–]\s*)?((?:19|20)\d{2})", re.I)
INTERESTING_PAGE = re.compile(r"(contact|book|appoint|schedul|service|pric|rate|faq|question|form|new-?(patient|client)|intake|about|quote|estimate|order|wholesale|account|credit|download)", re.I)
# Admin-pain signals (2026-11-29 lead offer: remove one weekly admin chore). Each is a hypothesis about
# paper- or quote-heavy back-office work; the email asks, the owner confirms.
FAX_NUMBER = re.compile(r"\bfax\b\s*(?:number|no\.?)?\s*[:#.]?\s*(?:\+?\d{1,2}[\s.-]?)?\(?\d{2,4}\)?[\s.-]?\d{3,4}[\s.-]?\d{3,4}", re.I)
ADMIN_PDF = re.compile(r"(order|quote|estimate|credit|account.?(application|setup|form)|rental|work.?order|requisition|purchase|application)", re.I)
EMAIL_ORDERS = re.compile(r"\b((e-?mail|fax|send) (us )?(your )?(purchase )?orders?\b|orders? (can|may) (also )?be (e-?mailed|faxed)|(e-?mail|fax) (all )?(orders?|p\.?o\.?s?|purchase orders?) to)", re.I)
QUOTE_WORDS = re.compile(r"\b((request|get|free|ask for) (a |an |your )?(free )?(quote|estimate)s?|quote request|estimate request)\b", re.I)

# Review complaint themes. Phrases are written as complaints, so "always answers the phone" does not match.
REVIEW_THEMES = {
    "review_phone_unreachable": re.compile(
        r"(no ?one|nobody|never) (answer|answers|answered|picks? up|picked up)|"
        r"(couldn'?t|could not|can'?t|cannot|unable to) (get through|reach (them|anyone|the (clinic|salon|office))|get a ?hold)|"
        r"(went|goes|straight) to voice ?mail|voice ?mail (is )?(full|box is full)|"
        r"(phone|line) (just )?(rings|rang|kept ringing)|hard to (reach|get a ?hold)|never (called|call) (me )?back|"
        r"(didn'?t|did not|never) (return|returned) (my )?(call|calls|voicemail|message)", re.I),
    "review_slow_reply": re.compile(
        r"never (heard back|got a (reply|response)|replied|responded|got back to me)|"
        r"no (reply|response) (to|from|after)|(didn'?t|did not|never) (respond|reply|answer) to (my )?(email|message|messages|dm|inquiry|enquiry)|"
        r"(emailed|messaged|texted) (them )?(\w+ )?(times|twice) (and|with) no", re.I),
    "review_booking_friction": re.compile(
        r"double.?booked|(hard|difficult|impossible|nightmare) to (book|get an appointment|schedule)|"
        r"(lost|no record of|forgot) (my )?(appointment|booking)|(they )?(cancel+ed|rescheduled) (my|our) appointment|"
        r"booking (system|process) (is|was) (a mess|terrible|confusing|awful)|mixed up (my )?(appointment|booking)|"
        r"showed up (for my appointment )?and (they|there) (had|was) no", re.I),
    "review_no_notice": re.compile(
        r"(call|text|message|email|notice|heads.?up) (beforehand|before ?hand|in advance)|"
        r"(wasn'?t|was not|weren'?t|were not|never) (informed|told|notified|contacted)|no (note|sign|notice|call|warning)[,.!]|"
        r"(nobody|no one) (told|informed|notified|let) (me|us)|"
        r"repeated(ly)? reschedul|(near.?)?zero (proactive )?communication|(every|each) update came because I chased|"
        r"(never|didn'?t|did not) show(ed)? up.{0,60}(no|without) (a |any )?(call|phone call|notice|attempt)", re.I),
    "review_outdated_site_info": re.compile(
        r"different price|price (on|listed on|shown on) (the|their|your) (website|site)|"
        r"(website|site) (said|says|shows|showed|listed|lists) .{0,40}(but|yet|however)|"
        r"(keep|kept) (the|their|your) (website|site|hours) (up ?dated|current)|(website|site|google) (is|was) (out ?dated|out of date|wrong)", re.I),
    "review_quote_followup": re.compile(
        r"(never|didn'?t|did not) (get|got|receive|received|send|sent|give|gave|provide|provided) (me |us )?(a |an |the |my |our |any )?(written )?(quote|estimate)|"
        r"(still|been) waiting (\w+ ){0,3}(for|on) (a |an |the |my |our )?(quote|estimate)|"
        r"(quote|estimate) (never (came|arrived|showed)|took (forever|weeks|months))|"
        r"no (follow.?up|response|word) (on|after|about) (the |my |our )?(quote|estimate)|"
        r"took ([\w/.]+ ){0,4}(weeks?|months?) to (provide|send|get|give)( me| us)? ([\w/.-]+ ){0,6}(quote|estimate)", re.I),
    "review_billing_mixup": re.compile(
        r"(billed|charged|invoiced) (me |us )?(twice|two times|incorrectly|wrong|the wrong)|double.?(billed|charged)|"
        r"(invoice|bill) (was|were|had) (wrong|incorrect|mistakes|errors)|wrong (invoice|bill)\b|"
        r"never (sent|got|received|gave) (me |us )?(an |the |my |a )?(invoice|receipt)|"
        r"(billing|invoice|invoicing) (error|mistake|mix.?up|issue|nightmare|mess)", re.I),
    "review_wait_time": re.compile(
        r"waited (for )?(over |more than |almost |nearly )?(\d+|an?|two|three|forty|thirty)\s*(min|minutes|mins|hour|hours|hrs)|"
        r"(\d+|an?) (hour|minutes?) (late|past my appointment)", re.I),
}

CATALOG = {
    # id: (kind, title, weight, offer, question)
    "review_phone_unreachable": ("ai_opportunity", "Customers say they can't get through by phone", 9,
        "AI receptionist that answers every call, books or texts back, and logs each call for staff",
        "How do you handle calls that come in while everyone is with a client?"),
    "review_slow_reply": ("ai_opportunity", "Customers say messages or emails go unanswered", 8,
        "Instant replies to email, website and Instagram inquiries, drafted from your own FAQ and routed to staff",
        "Who answers website and Instagram messages at the moment, and how fast can they usually get to them?"),
    "review_booking_friction": ("ai_opportunity", "Reviews describe booking mix-ups", 8,
        "Online booking with automatic confirmations and reminders",
        "How are appointments booked and confirmed right now?"),
    "review_no_notice": ("ai_opportunity", "Reviews say clients weren't told about a change in time", 8,
        "Automatic texts to booked clients when something changes: closures, delays, cancellations",
        "When you have to cancel or move appointments last minute, how do clients find out?"),
    "review_outdated_site_info": ("defect", "Reviews say the website shows old prices, hours or details", 7,
        "Update the site and keep prices and hours in one place that feeds the site and Google",
        "Who updates prices and hours on the website when they change?"),
    "review_wait_time": ("ai_opportunity", "Reviews mention long waits past the appointment time", 4,
        "Automatic 'running late' texts so clients know before they arrive",
        "When the schedule runs behind, how do clients find out?"),
    "review_quote_followup": ("ai_opportunity", "Reviews say a quote or estimate never came", 9,
        "Every quote logged and followed up: AI drafts each follow-up from the actual quote, you approve it before it goes",
        "How do you keep track of quotes you've sent that haven't been answered yet?"),
    "review_billing_mixup": ("ai_opportunity", "Reviews describe invoice or billing mix-ups", 7,
        "Invoices and receipts built from the job record automatically and checked before they go out",
        "How are invoices made today: from your accounting software, a template, or by hand?"),
    "email_orders": ("ai_opportunity", "Customers are asked to email or fax their orders", 7,
        "Emailed or faxed orders read by AI into your order system or spreadsheet, with a confirmation sent back",
        "When an order comes in by email, how does it get into your system?"),
    "pdf_business_forms": ("ai_opportunity", "Order, quote or account forms are PDFs to print or email back", 7,
        "An online version that feeds your system directly, or AI that reads the PDFs that come back",
        "When a customer sends one of those PDF forms back, who types it in, and where?"),
    "fax_listed": ("ai_opportunity", "The site lists a fax number", 6,
        "Orders and forms that arrive by fax or email read by AI straight into your system",
        "Do orders or forms still come in by fax or email that someone types in by hand?"),
    "quote_request_form": ("ai_opportunity", "The site takes quote requests", 4,
        "Every quote request logged, answered and followed up until it's won or closed",
        "What happens to a quote after you send it, if the customer goes quiet?"),
    "unanswered_reviews": ("ai_opportunity", "Most recent Google reviews have no owner reply", 6,
        "Review replies drafted by AI in your voice for you to approve in one tap",
        "Is replying to reviews something you'd like to do more of if it took seconds?"),
    "unanswered_negative_reviews": ("ai_opportunity", "Recent low-star reviews have no owner reply", 7,
        "Alert for every low-star review with a calm reply drafted for you to approve",
        "Do you get notified when a low-star review comes in?"),
    "no_online_booking": ("missing_feature", "No online booking found on the site or Google profile", 7,
        "Online booking plus an assistant that answers questions and books after hours",
        "Do most clients book by phone today, or would online booking help?"),
    "call_to_book": ("missing_feature", "The site asks people to call to book", 6,
        "Online booking or an AI receptionist so people can book without a call",
        "What share of your bookings come in by phone?"),
    "after_hours_gap": ("ai_opportunity", "Closed evenings or weekends with no way to book or ask then", 5,
        "After-hours assistant on the site that answers common questions and takes booking requests",
        "What happens when someone wants to book at 9 pm?"),
    "pdf_intake_forms": ("missing_feature", "Intake or consent forms are PDFs to print", 6,
        "Online intake forms clients fill in on their phone before the visit",
        "Do clients still fill in paper forms when they arrive?"),
    "no_chat_or_faq": ("missing_feature", "No FAQ page and no chat on the site", 3,
        "FAQ assistant trained on your services, prices and policies",
        "Which questions do you answer over and over by phone?"),
    "no_website_on_google": ("missing_feature", "Busy Google profile with no website listed", 7,
        "A simple site with services, prices and online booking, linked from the Google profile",
        "Do people ask you for prices or a link to book that you end up sending by hand?"),
    "site_down": ("defect", "The website linked from Google does not load", 9,
        "Get the site back up and watch it so it can't go down unnoticed",
        ""),
    "broken_links": ("defect", "Links on the site lead to error pages", 7,
        "Fix the broken pages and add a monthly link check",
        ""),
    "no_https": ("defect", "The site does not load securely (no https)", 7,
        "Move the site to https so browsers stop showing 'Not secure'",
        ""),
    "no_mobile_viewport": ("defect", "The site is not set up for phones", 6,
        "Make the site work properly on phones",
        ""),
    "slow_mobile": ("defect", "Slow on phones (Google PageSpeed)", 5,
        "Speed up the mobile site",
        ""),
    "stale_copyright": ("defect", "Footer year is out of date", 2,
        "Refresh the site so it doesn't look abandoned",
        ""),
    "placeholder_text": ("defect", "Template placeholder text is still on the site", 6,
        "Replace leftover template text",
        ""),
    "no_click_to_call": ("defect", "Phone number on the site is not tappable", 3,
        "Make the phone number tap-to-call on mobile",
        ""),
}


# --------------------------------------------------------------- HTML parsing

class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.srcs: list[str] = []
        self.forms = 0
        self.form_fields: list[str] = []
        self.viewport = False
        self.title = ""
        self.description = ""
        self._in_title = False
        self._skip = 0
        self._link_text: list[str] | None = None
        self._href = ""
        self.text: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        if tag in ("script", "iframe", "img", "link", "embed") and (a.get("src") or a.get("href")):
            self.srcs.append(a.get("src") or a.get("href"))
        if tag == "a" and a.get("href"):
            self._href, self._link_text = a["href"], []
        if tag == "form":
            self.forms += 1
        if tag in ("input", "textarea", "select"):
            self.form_fields.append((a.get("type") or tag).lower())
        if tag == "meta":
            name = (a.get("name") or a.get("property") or "").lower()
            if name == "viewport":
                self.viewport = True
            if name in ("description", "og:description") and not self.description:
                self.description = a.get("content", "")
        if tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1
        if tag == "a" and self._link_text is not None:
            self.links.append((self._href, " ".join(self._link_text).strip()))
            self._link_text = None
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._skip:
            return
        if self._link_text is not None:
            self._link_text.append(data.strip())
        if data.strip():
            self.text.append(data.strip())


def parse_page(url: str, body: str) -> dict:
    p = PageParser()
    try:
        p.feed(body)
    except Exception:  # malformed HTML: keep what was parsed
        pass
    base = url
    links = []
    for href, text in p.links:
        href = htmllib.unescape(href.strip())
        if href.startswith(("javascript:", "#")):
            continue
        links.append({"href": href if href.startswith(("mailto:", "tel:", "sms:")) else urllib.parse.urljoin(base, href), "text": text[:80]})
    return {
        "url": url, "title": p.title.strip()[:150], "description": p.description[:200], "viewport": p.viewport,
        "forms": p.forms, "form_fields": sorted(set(p.form_fields)), "links": links,
        "srcs": [urllib.parse.urljoin(base, s) for s in p.srcs][:300], "text": " ".join(p.text)[:60_000],
        "raw_markers": " ".join(re.findall(r"https?://[^\s\"'<>]+", body))[:40_000],
    }


# --------------------------------------------------------------- fetching

def fetch(url: str, method: str = "GET", timeout: int = 20) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,*/*;q=0.8", "Accept-Language": "en-CA,en;q=0.8"}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            ctype = r.headers.get("Content-Type", "")
            body = r.read(MAX_BYTES).decode(r.headers.get_content_charset() or "utf-8", "replace") if method == "GET" and "html" in ctype else ""
            return {"status": r.status, "final_url": r.geturl(), "content_type": ctype, "body": body}
    except urllib.error.HTTPError as e:
        return {"status": e.code, "final_url": url, "content_type": "", "body": ""}
    except Exception as e:  # DNS, TLS, timeout
        return {"status": None, "final_url": url, "content_type": "", "body": "", "error": f"{type(e).__name__}: {e}"[:200]}


def same_site(a: str, b: str) -> bool:
    return orr.domain_of(a) == orr.domain_of(b)


def scan_site(website: str, max_pages: int, fetcher=fetch) -> dict:
    """Fetch the homepage and a few telling internal pages; check internal links for errors."""
    out = {"website": website, "pages": [], "broken_links": [], "https": None, "error": ""}
    if not website:
        out["error"] = "no website"
        return out
    start = website if "://" in website else "https://" + website
    home = fetcher(start)
    if home.get("status") is None and start.startswith("https://"):
        home = fetcher("http://" + start[len("https://"):])
    if not home.get("body"):
        out["error"] = home.get("error") or f"homepage returned {home.get('status')} with no HTML"
        out["status"] = home.get("status")
        return out
    out["https"] = home["final_url"].startswith("https://")
    out["final_url"] = home["final_url"]
    pages = [parse_page(home["final_url"], home["body"])]
    seen = {home["final_url"].rstrip("/")}
    candidates = [l for l in pages[0]["links"] if l["href"].startswith("http") and same_site(l["href"], home["final_url"])
                  and "/cdn-cgi/" not in l["href"]  # Cloudflare email-obfuscation links 404 for bots, fine for people
                  and not l["href"].lower().endswith((".pdf", ".jpg", ".png", ".jpeg", ".webp", ".zip"))]
    picked = [l for l in candidates if INTERESTING_PAGE.search(l["href"] + " " + l["text"])]
    for l in picked:
        u = l["href"].split("#")[0].rstrip("/")
        if u in seen or len(pages) > max_pages:
            continue
        seen.add(u)
        r = fetcher(l["href"])
        if r.get("body"):
            pages.append(parse_page(r["final_url"], r["body"]))
        elif r.get("status") and r["status"] >= 400 and r["status"] not in BLOCKED_STATUSES:
            out["broken_links"].append({"url": l["href"], "status": r["status"], "link_text": l["text"], "found_on": home["final_url"]})
    # Check the remaining internal links (HEAD, GET fallback) for 404/5xx.
    checked = 0
    for l in candidates:
        u = l["href"].split("#")[0].rstrip("/")
        if u in seen or checked >= MAX_LINK_CHECKS:
            continue
        seen.add(u)
        checked += 1
        r = fetcher(l["href"], "HEAD")
        if r.get("status") in (405, 501) or r.get("status") is None:
            r = fetcher(l["href"])
        if r.get("status") and r["status"] >= 400 and r["status"] not in BLOCKED_STATUSES:
            out["broken_links"].append({"url": l["href"], "status": r["status"], "link_text": l["text"], "found_on": home["final_url"]})
    out["pages"] = [{k: v for k, v in p.items()} for p in pages]
    return out


# --------------------------------------------------------------- analysis

def site_signals(site: dict, phone: str, as_of: dt.date) -> dict:
    pages = site.get("pages") or []
    blob = " ".join(" ".join(p["srcs"]) + " " + " ".join(l["href"] for l in p["links"]) + " " + p["raw_markers"] for p in pages)
    text = " ".join(p["text"] for p in pages)
    home = pages[0] if pages else {}
    booking = sorted({name for name, pat in BOOKING_PROVIDERS.items() if re.search(pat, blob, re.I)})
    chat = sorted({name for name, pat in CHAT_WIDGETS.items() if re.search(pat, blob, re.I)})
    faq = any(re.search(r"\bfaq|frequently asked|questions\b", l["href"] + " " + l["text"], re.I) for p in pages for l in p["links"])
    pdf_forms = sorted({l["href"] for p in pages for l in p["links"]
                        if l["href"].lower().split("?")[0].endswith(".pdf") and FORM_PDF.search(l["href"] + " " + l["text"])
                        and not NOT_FORM_PDF.search(l["href"] + " " + l["text"])})
    years = [int(y) for y in COPYRIGHT.findall(" ".join(p["text"] for p in pages[:1]))]
    admin_pdfs = sorted({l["href"] for p in pages for l in p["links"]
                         if l["href"].lower().split("?")[0].endswith(".pdf") and ADMIN_PDF.search(l["href"] + " " + l["text"])
                         and not NOT_FORM_PDF.search(l["href"] + " " + l["text"]) and l["href"] not in pdf_forms})
    fax = FAX_NUMBER.search(text)
    email_orders = EMAIL_ORDERS.search(text)
    quote_words = QUOTE_WORDS.search(text + " " + " ".join(l["text"] for p in pages for l in p["links"]))
    tel_links = any(l["href"].startswith("tel:") for p in pages for l in p["links"])
    call_to_book = CALL_TO_BOOK.search(text)
    placeholder = PLACEHOLDER_TEXT.search(home.get("text", ""))
    return {
        "fetched": bool(pages), "pages_read": [p["url"] for p in pages],
        "booking_providers": booking, "book_words": bool(BOOK_WORDS.search(text)), "chat_widgets": chat, "faq_page": faq,
        "pdf_forms": pdf_forms[:5], "admin_pdfs": admin_pdfs[:5], "fax": fax.group(0) if fax else "",
        "email_orders": email_orders.group(0) if email_orders else "", "quote_words": quote_words.group(0) if quote_words else "",
        "copyright_year": max(years) if years else None,
        "https": site.get("https"), "viewport": home.get("viewport"), "tel_link": tel_links, "phone_known": bool(orr.digits(phone)),
        "call_to_book": call_to_book.group(0) if call_to_book else "", "placeholder": placeholder.group(0) if placeholder else "",
        "contact_form": any(p["forms"] and ("textarea" in p["form_fields"] or "email" in p["form_fields"]) for p in pages),
        "broken_links": site.get("broken_links", []), "fetch_error": site.get("error", ""),
        "stale_year": bool(years) and max(years) < as_of.year - 1,
    }


def snippet(text: str, match: re.Match, width: int = 170) -> str:
    s, e = max(0, match.start() - width // 2), min(len(text), match.end() + width // 2)
    return ("…" if s else "") + text[s:e].replace("\n", " ").strip() + ("…" if e < len(text) else "")


def review_signals(reviews: list[dict], as_of: dt.date) -> dict:
    with_text = [r for r in reviews if (r.get("text") or r.get("textTranslated"))]
    replied = [r for r in with_text if r.get("responseFromOwnerText")]
    low = [r for r in reviews if (r.get("stars") or 5) <= 3]
    low_unreplied = [r for r in low if not r.get("responseFromOwnerText")]
    themes: dict[str, list[dict]] = {}
    for r in reviews:
        text = r.get("textTranslated") or r.get("text") or ""
        for theme, pat in REVIEW_THEMES.items():
            m = pat.search(text)
            if m:
                themes.setdefault(theme, []).append({"stars": r.get("stars"), "date": (r.get("publishedAtDate") or "")[:10],
                                                     "quote": snippet(text, m), "review_url": r.get("reviewUrl", ""),
                                                     "owner_replied": bool(r.get("responseFromOwnerText"))})
    sensitive = [snippet(r.get("text") or "", SENSITIVE.search(r.get("text") or "")) for r in low if SENSITIVE.search(r.get("text") or "")]
    return {"reviews_read": len(reviews), "with_text": len(with_text), "owner_replied": len(replied), "sensitive": sensitive[:2],
            "reply_rate": round(len(replied) / len(with_text), 2) if with_text else None,
            "low_star": len(low), "low_star_unreplied": len(low_unreplied), "themes": themes}


def hours_signals(opening_hours: list[dict]) -> dict:
    closed_days, early_close = [], []
    for d in opening_hours or []:
        h = (d.get("hours") or "").replace(" ", " ").strip()
        if not h or h.lower().startswith("closed"):
            closed_days.append(d.get("day"))
            continue
        if re.search(r"24 hours", h, re.I):
            continue
        m = re.findall(r"(\d{1,2})(?::(\d{2}))?\s*([AP]M)", h, re.I)
        if m:
            hr, _, ap = m[-1]
            close = (int(hr) % 12) + (12 if ap.upper() == "PM" else 0)
            if close <= 18:
                early_close.append(d.get("day"))
    return {"closed_days": closed_days, "closes_by_6pm": early_close, "known": bool(opening_hours)}


def build_findings(sig: dict, rev: dict, hrs: dict, google_booking: bool, enrich: dict,
                   review_count: int = 0) -> tuple[list[dict], list[str]]:
    f: list[dict] = []
    counter: list[str] = []

    def add(fid, confidence, evidence, strength=1.0):
        kind, title, weight, offer, question = CATALOG[fid]
        f.append({"id": fid, "kind": kind, "title": title, "confidence": confidence, "evidence": evidence,
                  "offer": offer, "question": question, "score": round(weight * strength, 1),
                  "needs_browser_check": confidence == "hypothesis"})

    # Reviews: observed, quoted.
    for theme, hits in rev["themes"].items():
        strength = min(2.0, 0.7 + 0.3 * len(hits) + 0.2 * sum(1 for h in hits if (h["stars"] or 5) <= 3))
        add(theme, "observed", [f"{h['stars']}★ {h['date']}: \"{h['quote']}\"" for h in hits[:3]], strength)
    if rev["sensitive"]:
        counter.append("Recent low-star reviews raise conduct concerns; do not pitch review replies or anything about reviews")
    elif rev["with_text"] >= 8 and rev["reply_rate"] is not None:
        if rev["reply_rate"] <= 0.2:
            add("unanswered_reviews", "observed", [f"Owner replied to {rev['owner_replied']} of the {rev['with_text']} newest reviews with text"])
        elif rev["reply_rate"] >= 0.7:
            counter.append(f"Owner replies to most reviews ({rev['owner_replied']}/{rev['with_text']})")
    if rev["low_star_unreplied"] >= 1 and rev["low_star"] and not rev["sensitive"]:
        add("unanswered_negative_reviews", "observed",
            [f"{rev['low_star_unreplied']} of {rev['low_star']} recent reviews at 3★ or lower have no owner reply"],
            min(1.5, 0.8 + 0.2 * rev["low_star_unreplied"]))

    has_booking = bool(sig.get("booking_providers")) or google_booking
    if sig.get("booking_providers"):
        counter.append("Online booking found on the site: " + ", ".join(sig["booking_providers"]))
    if google_booking:
        counter.append("Google profile has a booking link")
    if sig.get("chat_widgets"):
        counter.append("Chat on the site: " + ", ".join(sig["chat_widgets"]))

    err = sig.get("fetch_error") or ""
    if err == "no website" and review_count >= 20:
        # Hypothesis: the July 2026 'no site' pitch was wrong (noindexed site). Search before claiming.
        add("no_website_on_google", "hypothesis", [f"Google profile lists no website; {review_count} reviews"])
    elif err and err != "no website" and "returned 401" not in err and "returned 403" not in err and "returned 429" not in err:
        add("site_down", "hypothesis", [f"Fetch of the Google-listed site failed: {err}"])
    if sig.get("fetched"):
        if not has_booking:
            if sig.get("call_to_book"):
                add("call_to_book", "observed", [f"Site text: \"{sig['call_to_book']}\""])
            add("no_online_booking", "hypothesis",
                ["No booking provider in the fetched HTML of: " + ", ".join(sig["pages_read"][:4]),
                 "Google profile has no booking link"])
            if hrs.get("known") and (hrs["closed_days"] or len(hrs["closes_by_6pm"]) >= 4) and not sig.get("chat_widgets"):
                add("after_hours_gap", "hypothesis",
                    [f"Google hours: closed {', '.join(hrs['closed_days']) or 'none'}; closes by 6 pm on {len(hrs['closes_by_6pm'])} days"])
        if sig.get("pdf_forms"):
            add("pdf_intake_forms", "observed", sig["pdf_forms"][:3])
        if sig.get("admin_pdfs"):
            add("pdf_business_forms", "observed", sig["admin_pdfs"][:3])
        if sig.get("email_orders"):
            add("email_orders", "observed", [f"Site text: \"{sig['email_orders']}\""])
        if sig.get("fax"):
            add("fax_listed", "observed", [f"Site text: \"{sig['fax']}\""])
        if sig.get("quote_words") and sig.get("contact_form"):
            add("quote_request_form", "observed", [f"Site text: \"{sig['quote_words']}\" with a form on the site"])
        if not sig.get("chat_widgets") and not sig.get("faq_page"):
            add("no_chat_or_faq", "hypothesis", ["No chat script and no FAQ link in the fetched pages"])
        if sig.get("broken_links"):
            add("broken_links", "observed", [f"{b['status']} {b['url']} (link '{b['link_text']}')" for b in sig["broken_links"][:4]],
                min(1.5, 0.8 + 0.2 * len(sig["broken_links"])))
        if sig.get("https") is False:
            add("no_https", "observed", ["Homepage ended on an http:// address"])
        if sig.get("viewport") is False:
            add("no_mobile_viewport", "observed", ["Homepage has no <meta name=viewport> tag"])
        if sig.get("stale_year"):
            add("stale_copyright", "observed", [f"Footer copyright year {sig['copyright_year']}"])
        if sig.get("placeholder"):
            add("placeholder_text", "observed", [f"Homepage text: \"{sig['placeholder']}\""])
        if sig.get("phone_known") and not sig.get("tel_link"):
            add("no_click_to_call", "hypothesis", ["No tel: link in the fetched pages"])
    ps = enrich.get("pagespeed_mobile")
    if isinstance(ps, (int, float)) and ps < 50:
        add("slow_mobile", "observed", [f"PageSpeed mobile {ps}/100, largest paint {enrich.get('largest_paint')}"])
    f.sort(key=lambda x: (-x["score"], x["confidence"] != "observed"))
    return f, counter


# --------------------------------------------------------------- command

def group_places(items: list[dict]) -> dict[str, list[dict]]:
    """Same keys as outreach_router.business_key / places_to_seed: website domain, else place id."""
    groups: dict[str, list[dict]] = {}
    for it in items:
        key = orr.domain_of(it.get("website") or "") or "place:" + (it.get("placeId") or orr.slug(it.get("title", "")))
        groups.setdefault(key, []).append(it)
    return groups


def cmd_scan(a, fetcher=fetch) -> int:
    run = Path(a.run)
    as_of = dt.date.fromisoformat(a.as_of)
    seed = orr.read_seed(run)
    places = group_places(orr.read_json(run / "raw" / "apify_places.json", "Run `outreach_router.py find` first."))
    enrich_path = run / "raw" / "enrichment.json"
    enrich = {orr.enrichment_key(r): r for r in (json.loads(enrich_path.read_text(encoding="utf-8")) if enrich_path.exists() else [])}
    cache_path = run / "raw" / "site_scan.json"
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() and not a.force else {}

    results = []
    for row in seed:
        key = orr.business_key(row)
        items = places.get(key, [])
        reviews = [r for it in items for r in (it.get("reviews") or [])]
        google_booking = any(it.get("bookingLinks") or it.get("reserveTableUrl") or it.get("tableReservationLinks") for it in items)
        hours = (items[0].get("openingHours") if items else []) or []
        if a.no_fetch:
            site = cache.get(key) or {"website": row.get("website", ""), "pages": [], "broken_links": [], "error": "not fetched (--no-fetch)"}
        elif key in cache:
            site = cache[key]
        else:
            site = scan_site(row.get("website", ""), a.max_pages, fetcher)
            cache[key] = site
            print(f"scanned {row['business_name']}: {len(site.get('pages') or [])} pages{(' - ' + site['error']) if site.get('error') else ''}")
        sig = site_signals(site, row.get("phone", ""), as_of)
        rev = review_signals(reviews, as_of)
        hrs = hours_signals(hours)
        rc = int(row["review_count"]) if str(row.get("review_count") or "").isdigit() else 0
        findings, counter = build_findings(sig, rev, hrs, google_booking, enrich.get(key, {}), rc)
        results.append({
            "key": key, "business_name": row["business_name"], "niche": row.get("niche", ""), "website": row.get("website", ""),
            "google_url": row.get("source_url", ""), "rating": row.get("rating"), "review_count": row.get("review_count"),
            "site": {k: sig[k] for k in ("fetched", "pages_read", "booking_providers", "chat_widgets", "faq_page", "contact_form", "fetch_error")},
            "reviews": {k: rev[k] for k in ("reviews_read", "with_text", "owner_replied", "reply_rate", "low_star", "low_star_unreplied")},
            "thin_demand": not str(row.get("review_count") or "").isdigit() or int(row.get("review_count")) < 20,
            "hours": hrs, "counter_evidence": counter, "opportunities": findings,
            "top": findings[0]["id"] if findings else None,
        })
    # Cache holds parsed pages (text, links, script URLs), not raw HTML, so reruns need no network.
    orr.write_json(cache_path, cache)
    orr.write_json(run / "raw" / "opportunities.json", {"as_of": as_of.isoformat(), "businesses": results})
    (run / "OPPORTUNITIES.md").write_text(render_md(results, as_of), encoding="utf-8")
    print(f"{len(results)} businesses -> {run / 'raw' / 'opportunities.json'} and {run / 'OPPORTUNITIES.md'}")
    return 0


def render_md(results: list[dict], as_of: dt.date) -> str:
    md = [f"# Opportunity scan - {as_of}", "",
          "What the scan saw per business, strongest first. `observed` = seen directly (still re-check it);",
          "`hypothesis` = absent from the raw HTML only, confirm in a real browser before using it. Nothing was sent.", ""]
    for r in sorted(results, key=lambda x: -(x["opportunities"][0]["score"] if x["opportunities"] else 0)):
        rv = r["reviews"]
        md += [f"## {r['business_name']}", "",
               f"{r['niche']} · {r['rating']}★ ({r['review_count']} reviews) · {r['website'] or 'no website'}",
               f"Reviews read: {rv['reviews_read']}, owner replied to {rv['owner_replied']}/{rv['with_text']}"
               + (f" · site fetch: {r['site']['fetch_error']}" if r["site"]["fetch_error"] else ""), ""]
        if r.get("thin_demand"):
            md += [f"Thin demand evidence ({r['review_count'] or 0} Google reviews): verify the business is active before pitching.", ""]
        if r["counter_evidence"]:
            md.append("Already has: " + "; ".join(r["counter_evidence"]))
            md.append("")
        if not r["opportunities"]:
            md += ["No opportunity found. Do not pitch.", ""]
            continue
        md += ["| Score | Finding | Confidence | Evidence | Offer |", "|---|---|---|---|---|"]
        for o in r["opportunities"][:6]:
            ev = " / ".join(o["evidence"])[:300].replace("|", "\\|")
            md.append(f"| {o['score']} | {o['title']} | {o['confidence']} | {ev} | {o['offer']} |")
        md.append("")
    return "\n".join(md) + "\n"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("--run", required=True)
    s.add_argument("--as-of", required=True)
    s.add_argument("--max-pages", type=int, default=6)
    s.add_argument("--no-fetch", action="store_true", help="use cached site_scan.json only; no network")
    s.add_argument("--force", action="store_true", help="refetch sites even if cached")
    a = p.parse_args(argv)
    try:
        return cmd_scan(a)
    except orr.InputError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    except ValueError as err:
        print(f"error: {err} (dates are YYYY-MM-DD)", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
