# Line Scanner

A scheduled scraper plus a static website. No server to run.

## How it works
1. `scanner/sources.json` lists the pages to read.
2. `scanner/scan.py` downloads each page, saves every table on it (all stats) to `docs/data/raw/`, and builds `docs/data/dvp.json` for the site.
3. A GitHub Action runs it daily and commits the new data. GitHub Pages serves `docs/`.
4. If a page's layout changes and table parsing finds nothing, Claude reads the page text and extracts the numbers (needs an API key, optional).

## Setup
1. Create a GitHub repo and push this folder.
2. Settings → Pages → deploy from branch `main`, folder `/docs`.
3. Optional: Settings → Secrets → add `ANTHROPIC_API_KEY` for the fallback.
4. Actions → "Refresh data" → Run workflow. Read the log: `[WARN]` lines tell you which source needs adjusting.

## Local run
    pip install -r requirements.txt && python -m playwright install chromium
    python scanner/scan.py
    python -m pytest tests

## Before you rely on it
- Check each site's terms of service and robots.txt. Automated access may be restricted. Keep the schedule to once a day. FantasyPros and others sell data access if you need something sturdier.
- The scraper was only tested on synthetic tables, not on the live pages. Expect to tune sources.json after the first run.
- Adding any page: add an entry to sources.json. Without a "dvp" block it is saved in full to docs/data/raw/ for you to use.
