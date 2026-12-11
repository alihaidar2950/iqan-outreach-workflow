# Personal first email (Ali's standard since 2026-12-03)

Ali, after reading the first five: "this is how I expect you to write or draft emails to random
restaurants or cafes. Make it more personal, make it less spammy. Describe my background, what I do.
People need trust." Replaces the plain "no image in email 1" shape for cold emails to local businesses.

## Shape, in this order

1. **Subject:** a moment from their day, honest, under about 9 words ("When someone wants a tiramisu at 10 pm").
2. **Greeting:** the owner's first name when a page or article names them.
3. **Their story:** one or two sentences about something real: how they started, an award, what people love.
   Never their review count, a page-speed score, a complaint or anything about health or children by name.
4. **Who Ali is and why he's writing:**
   > I'm Ali, a software developer here in Ottawa. I've spent over eight years building software and
   > automation at companies like Ford, Ericsson and Cerio. Now I co-run IQAN, where I build websites,
   > online ordering and AI assistants for local businesses. I'm writing because I had an idea for your [orders/bookings/site].
5. **One problem**, taken from their own live page, and the sample made for them.
6. **The sample as a picture in the body** (inline attachment, 420 px wide, alt text, marked "Sample"), using
   their own photo, menu items and prices. No links to concept sites.
7. **One easy question**, and an offer to come by when Ali can.
8. The opt-out line, then **the IQAN signature in every email** (Ali, 2026-12-04): paste `iqan-signature.html` and attach
   `iqan-signature-logo.png` inline (with a sample picture it is the second file, so `cid:att1`). It is his Gmail signature
   without the home address, so keep `includeSignature: false`. End the message itself with "Ali".

## Rules

- Never name Ali's current employer. No LinkedIn link or screenshot: it is his job-search profile.
- No prices in the first email. Check every fact on the live page the day it is written.
- Put finished emails in Gmail drafts. Nothing is sent until Ali says so. 10 a day by default; Ali asked for 50 in one day on 2026-12-04.
- To change a draft that has a picture, make a new one, then ask before deleting the old one.
- The problem must be one only that business has (Ali, 2026-12-04). Read its about, FAQ, order, booking and policy
  pages, and click its buttons and email links: the best finds were email links that open a wrong address, an order
  button that opens another branch, clashing opening hours, hidden spam links, and the site's own rules ("4 days' notice").
- Aim for about 115 words. Worked example with 50 emails: `clients/iqan/prospecting/emails-50-20261204/`.

## Who to write to (Ali, 2026-12-04)

- Yes: cafes and restaurants that look busy and invested in, HVAC, roofers, plumbers, lawyers, dentists and other businesses with money.
- No: pet businesses; bars, pubs, nightclubs or any place with alcohol on its menu or site (search the site text for it);
  home bakers, one-chair salons and others unlikely to pay.
- Free source when credits run out: open Google Maps in the built-in browser, scroll the results list and read each website link.

## When the sample is a whole new website (Ali, 2026-12-04)

- The email has a screenshot of the new site (520 px, clickable) **and** its link, then "If you like it, it's yours for $500, set up on
  your own web address." Say what to try on the page ("turn the key"). $500 is for these one-page sites; anything bigger is $1,000.
- The Gmail connector rewrites every link to a Google "Redirect Notice" page (checked in the raw message). Writing the email in Gmail
  itself should avoid it, but that takes Ali's OK. Example: `clients/iqan/prospecting/ten-sites-20261204/` (`emails.py`, `BRIEF.md`).
