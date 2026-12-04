#!/usr/bin/env python3
"""NBA player-prop lines (DraftKings and FanDuel) from SharpAPI -> docs/data/odds_nba.json.
Needs the SHARPAPI_KEY secret. The free plan allows 12 requests a minute, so requests are paced."""
import os, re, json, time, datetime, pathlib
import requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data"
BASE = "https://api.sharpapi.io/api/v1/odds"
MARKETS = [("player_points", "pts"), ("player_rebounds", "reb"), ("player_assists", "ast"), ("player_made_threes", "tpm")]
BOOKS = {"draftkings": "dk", "fanduel": "fd"}
PAUSE = 5.5          # seconds between requests (limit is 12 a minute)
MAX_PAGES = 8
NICK = {"ATL": "Hawks", "BKN": "Nets", "BOS": "Celtics", "CHA": "Hornets", "CHI": "Bulls", "CLE": "Cavaliers",
        "DAL": "Mavericks", "DEN": "Nuggets", "DET": "Pistons", "GSW": "Warriors", "HOU": "Rockets", "IND": "Pacers",
        "LAC": "Clippers", "LAL": "Lakers", "MEM": "Grizzlies", "MIA": "Heat", "MIL": "Bucks", "MIN": "Timberwolves",
        "NOR": "Pelicans", "NYK": "Knicks", "OKC": "Thunder", "ORL": "Magic", "PHI": "76ers", "PHO": "Suns",
        "POR": "Trail Blazers", "SAC": "Kings", "SAS": "Spurs", "TOR": "Raptors", "UTH": "Jazz", "WAS": "Wizards"}

def team_code(name):
    s = str(name or "")
    for code, nick in NICK.items():
        if re.search(rf"(?<![A-Za-z]){re.escape(nick)}(?![A-Za-z])", s): return code
    return None

def prob(o):
    return 100 / (o + 100) if o > 0 else -o / (-o + 100)

def parse(rows, st, props, events):
    """Fold rows into props[(event, player, stat, line)][book] = [over, under]."""
    for r in rows:
        book = BOOKS.get(str(r.get("sportsbook", "")).lower())
        player, ev = r.get("player_name"), r.get("event_id")
        sel = str(r.get("selection", "")).strip().lower()
        if not (book and player and ev) or sel not in ("over", "under"): continue
        try: line = float(r.get("line")); odds = int(round(float(r.get("odds_american"))))
        except (TypeError, ValueError): continue
        if abs(odds) < 100: continue
        events[ev] = {"t": r.get("event_start_time"), "a": team_code(r.get("away_team")), "h": team_code(r.get("home_team"))}
        props.setdefault((ev, player, st, line), {}).setdefault(book, [None, None])[0 if sel == "over" else 1] = odds

def pick_main(props):
    """Fallback when the API's main-line filter is ignored: keep, per event/player/stat/book, the line whose
    over and under are closest to even money."""
    best = {}
    for (ev, pl, st, line), books in props.items():
        for b, (o, u) in books.items():
            if o is None or u is None: continue
            gap = abs(prob(o) - prob(u))
            k = (ev, pl, st, b)
            if k not in best or gap < best[k][0]: best[k] = (gap, line, [o, u])
    out = {}
    for (ev, pl, st, b), (_, line, pair) in best.items():
        out.setdefault((ev, pl, st, line), {})[b] = pair
    return out

def fetch(key, market, main_only=True):
    rows, cursor = [], None
    for page in range(MAX_PAGES):
        params = {"league": "nba", "market": market, "limit": 200}
        if main_only: params["is_main_line"] = "true"
        if cursor: params["cursor"] = cursor
        for attempt in range(3):
            r = requests.get(BASE, params=params, headers={"X-API-Key": key}, timeout=45)
            time.sleep(PAUSE)
            if r.status_code == 429: print("       rate limited, waiting 20 s"); time.sleep(20); continue
            break
        if r.status_code != 200:
            try: err = r.json().get("error", {})
            except Exception: err = r.text[:150]
            print(f"       {market}: HTTP {r.status_code} {str(err)[:200]}"); break
        body = r.json(); got = body.get("data") or []
        rows += got
        pg = body.get("pagination") or {}
        if not (pg.get("has_more") and pg.get("next_cursor")): break
        cursor = pg["next_cursor"]
    return rows

def run():
    key = os.environ.get("SHARPAPI_KEY", "").strip()
    if not key: print("[skip] odds: no SHARPAPI_KEY secret, leaving the old odds file alone."); return
    props, events, per_market = {}, {}, {}
    for market, st in MARKETS:
        before = len(props)
        rows = fetch(key, market, True)
        mode = "main lines"
        if not rows:   # filter ignored or no rows: try everything and pick the main line ourselves
            rows = fetch(key, market, False); mode = "all lines, picked main"
            tmp = {}; parse(rows, st, tmp, events); props.update(pick_main(tmp)); parsed = True
        else:
            parse(rows, st, props, events)
        per_market[market] = {"rows": len(rows), "props": len(props) - before, "mode": mode}
    now = datetime.datetime.now(datetime.timezone.utc)
    keep = {}
    for k, v in props.items():
        ev = events.get(k[0], {})
        try: start = datetime.datetime.fromisoformat(str(ev.get("t")).replace("Z", "+00:00"))
        except ValueError: continue
        if start < now or (start - now).total_seconds() > 48 * 3600: continue
        if not (ev.get("a") and ev.get("h")): continue
        if all(p[0] is not None and p[1] is not None for p in v.values()): keep[k] = v
        else:
            v = {b: p for b, p in v.items() if p[0] is not None and p[1] is not None}
            if v: keep[k] = v
    used = {k[0] for k in keep}
    data = {"updated": now.strftime("%b %d, %Y %H:%M UTC"), "source": "SharpAPI (DraftKings and FanDuel, 60 second delay)",
            "events": {e: events[e] for e in used},
            "props": [[k[0], k[1], k[2], k[3], v] for k, v in sorted(keep.items(), key=lambda kv: (events[kv[0][0]]["t"], kv[0][1], kv[0][2]))]}
    print(f"       per market: {per_market}")
    if not data["props"]:
        print("[WARN] odds: no upcoming player props came back. Keeping the previous odds file."); return
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "odds_nba.json").write_text(json.dumps(data, separators=(",", ":")))
    print(f"[ok]   odds: {len(data['props'])} main-line props across {len(used)} games")

if __name__ == "__main__": run()
