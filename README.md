# IQAN client outreach workflow, end to end

From a Google Maps search to a researched, personal first email. Python 3.10+.

## The flow

1. **Find**: `outreach_router.py find`. Apify's Google Maps scraper pulls 20-30 businesses for one
   niche and one city (paid, about $0.006 a place). It skips duplicates by website.
2. **Audit**: `run_pipeline.py` (restaurants and food only) checks the website for gaps
   (no online ordering, weak customer journey).
3. **Enrich**: `outreach_router.py enrich`. PageSpeed mobile score, and Hunter.io for emails that
   aren't on the site.
4. **Scan**: `opportunity_scan.py scan`. Reads the Google reviews and the site (free, plain HTTP) for
   AI gaps (unanswered calls or messages in reviews, no booking after hours), missing features
   (no online booking, PDF forms) and defects (broken links, slow site).
5. **Prepare**: `outreach_router.py prepare` writes `review.json`, one entry per business.
6. **Verify and write**: a person (or an AI agent with a real browser) opens every site, keeps only
   gaps they can see, and writes one message per business. See `templates/outreach/personal_email.md`.
7. **Route**: `outreach_router.py route` gives each business one channel: email, Instagram DM list,
   phone list or skip. It refuses messages that overclaim ("you're losing customers").
8. **Send by hand, then record**: `outreach_router.py record` logs each one in a ledger, so nobody
   gets messaged twice.

There's also a **higher-paying track**: `hiring_signals.py` finds small companies hiring for manual
back-office work (job ads show the task and that there's a budget).

## Setup

Copy `.env.example` to `.env` in the folder you run from and fill in: `APIFY_API_TOKEN` (find), `PAGESPEED_API_KEY` (enrich) and,
optionally, `HUNTER_API_KEY` (free tier: 50 searches a month).
Commands and file formats: `tools/local_lead_pipeline/OUTREACH_ROUTER.md`.
The full workflow, with what worked and what didn't: `workflows/outreach_router.md`.

## What we learned

- 20-30 places give about 5 businesses worth writing to. Only about half publish an email.
- Batch template emails got 0 replies out of 27. Personal emails work better: their story, who you
  are, one real problem from their own page, and a sample made for them as a picture.
- Never send without reading each email first. Claim only what you saw yourself.

Folder paths in the docs refer to our own workspace layout. Adjust them to yours.


## Bonus: viral video finder (`skills/reel-viral-finder/`)

Finds the short videos in a niche that beat their own creator's usual views (outliers), so you can
study why they worked. TikTok and YouTube Shorts by handle, free through yt-dlp; Instagram from reel
links (likes and comments, as views aren't public). No keys needed.

```bash
pip install -U yt-dlp
python skills/reel-viral-finder/scripts/find_outliers.py --tiktok @handle1 @handle2 --youtube @handle3 --limit 30 --min-ratio 2
```

`SKILL.md` is the Claude Code skill: drop the folder into `~/.claude/skills/` and ask Claude
"what's going viral in my niche?". It explains why the top ones worked and writes your own take.
