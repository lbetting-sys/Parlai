#!/usr/bin/env python3
"""NBA, NFL and NHL player-prop lines (DraftKings and FanDuel) from SharpAPI -> docs/data/odds_nba.json, odds_nfl.json and odds_nhl.json.
Needs the SHARPAPI_KEY secret. The free plan allows 12 requests a minute, so requests are paced."""
import os, re, json, time, datetime, pathlib
import requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data"
BASE = "https://api.sharpapi.io/api/v1/odds"
NBA_MARKETS = [("player_points", "pts"), ("player_rebounds", "reb"), ("player_assists", "ast"), ("player_made_threes", "tpm")]
# NFL market names are my best guess from SharpAPI's naming; any that return nothing are reported in the log.
# Touchdown and interception props are left out on purpose: the model assumes a bell-curve, which fits yards and catches, not rare events.
NFL_MARKETS = [("player_passing_yards", "pyd"), ("player_rushing_yards", "ryd"), ("player_receiving_yards", "cyd"),
               ("player_receptions", "rec"), ("player_passing_attempts", "att"), ("player_passing_completions", "cmp"),
               ("player_rushing_attempts", "car"), ("player_rush_attempts", "car")]
# NHL market names are also guesses; the stat key is the column name used in nhl_players.json.
NHL_MARKETS = [("player_shots_on_goal", "shots_on_goal"), ("player_points", "points"),
               ("player_goals", "goals"), ("player_assists", "assists")]
BOOKS = {"draftkings": "dk", "fanduel": "fd"}
PAUSE = 5.5          # seconds between requests (limit is 12 a minute)
MAX_PAGES = 8
NICK = {"ATL": "Hawks", "BKN": "Nets", "BOS": "Celtics", "CHA": "Hornets", "CHI": "Bulls", "CLE": "Cavaliers",
        "DAL": "Mavericks", "DEN": "Nuggets", "DET": "Pistons", "GSW": "Warriors", "HOU": "Rockets", "IND": "Pacers",
        "LAC": "Clippers", "LAL": "Lakers", "MEM": "Grizzlies", "MIA": "Heat", "MIL": "Bucks", "MIN": "Timberwolves",
        "NOR": "Pelicans", "NYK": "Knicks", "OKC": "Thunder", "ORL": "Magic", "PHI": "76ers", "PHO": "Suns",
        "POR": "Trail Blazers", "SAC": "Kings", "SAS": "Spurs", "TOR": "Raptors", "UTH": "Jazz", "WAS": "Wizards"}

NFL_NICK = {"ARI": "Cardinals", "ATL": "Falcons", "BAL": "Ravens", "BUF": "Bills", "CAR": "Panthers", "CHI": "Bears",
            "CIN": "Bengals", "CLE": "Browns", "DAL": "Cowboys", "DEN": "Broncos", "DET": "Lions", "GB": "Packers",
            "HOU": "Texans", "IND": "Colts", "JAC": "Jaguars", "KC": "Chiefs", "LAC": "Chargers", "LAR": "Rams",
            "LV": "Raiders", "MIA": "Dolphins", "MIN": "Vikings", "NE": "Patriots", "NO": "Saints", "NYG": "Giants",
            "NYJ": "Jets", "PHI": "Eagles", "PIT": "Steelers", "SEA": "Seahawks", "SF": "49ers", "TB": "Buccaneers",
            "TEN": "Titans", "WAS": "Commanders"}
NHL_NICK = {"ANA": "Ducks", "BOS": "Bruins", "BUF": "Sabres", "CGY": "Flames", "CAR": "Hurricanes", "CHI": "Blackhawks",
            "COL": "Avalanche", "CBJ": "Blue Jackets", "DAL": "Stars", "DET": "Red Wings", "EDM": "Oilers", "FLA": "Panthers",
            "LAK": "Kings", "MIN": "Wild", "MTL": "Canadiens", "NSH": "Predators", "NJD": "Devils", "NYI": "Islanders",
            "NYR": "Rangers", "OTT": "Senators", "PHI": "Flyers", "PIT": "Penguins", "SJS": "Sharks", "SEA": "Kraken",
            "STL": "Blues", "TBL": "Lightning", "TOR": "Maple Leafs", "UTA": "Mammoth", "VAN": "Canucks",
            "VGK": "Golden Knights", "WSH": "Capitals", "WPG": "Jets"}
# league -> (SharpAPI league, markets, team nicknames, how far ahead to keep games in hours, max pages per market)
LEAGUES = {"nba": ("nba", NBA_MARKETS, NICK, 48, 8), "nfl": ("nfl", NFL_MARKETS, NFL_NICK, 7 * 24, 30),
           "nhl": ("nhl", NHL_MARKETS, NHL_NICK, 48, 8)}

def team_code(name, nick=None):
    s = str(name or "")
    for code, nick in (nick or NICK).items():
        if re.search(rf"(?<![A-Za-z]){re.escape(nick)}(?![A-Za-z])", s): return code
    return None

def prob(o):
    return 100 / (o + 100) if o > 0 else -o / (-o + 100)

def parse(rows, st, props, events, nick=None):
    """Fold rows into props[(event, player, stat, line)][book] = [over, under]."""
    for r in rows:
        book = BOOKS.get(str(r.get("sportsbook", "")).lower())
        player, ev = r.get("player_name"), r.get("event_id")
        sel = str(r.get("selection", "")).strip().lower()
        if not (book and player and ev) or sel not in ("over", "under"): continue
        try: line = float(r.get("line")); odds = int(round(float(r.get("odds_american"))))
        except (TypeError, ValueError): continue
        if abs(odds) < 100: continue
        events[ev] = {"t": r.get("event_start_time"), "a": team_code(r.get("away_team"), nick), "h": team_code(r.get("home_team"), nick)}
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

def fetch(key, league, market, main_only=True, max_pages=MAX_PAGES):
    rows, cursor = [], None
    for page in range(max_pages):
        params = {"league": league, "market": market, "limit": 200}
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

def run_league(key, name):
    league, markets, nick, hours, max_pages = LEAGUES[name]
    props, events, per_market = {}, {}, {}
    for market, st in markets:
        before = len(props)
        rows = fetch(key, league, market, True, max_pages)
        mode = "main lines"
        if not rows:   # filter ignored, or no rows for this market: try everything once and pick the main line ourselves
            rows = fetch(key, league, market, False, max_pages); mode = "all lines, picked main"
            tmp = {}; parse(rows, st, tmp, events, nick); props.update(pick_main(tmp))
        else:
            parse(rows, st, props, events, nick)
        per_market[market] = {"rows": len(rows), "props": len(props) - before, "mode": mode}
    now = datetime.datetime.now(datetime.timezone.utc)
    keep = {}
    for k, v in props.items():
        ev = events.get(k[0], {})
        try: start = datetime.datetime.fromisoformat(str(ev.get("t")).replace("Z", "+00:00"))
        except ValueError: continue
        if start < now or (start - now).total_seconds() > hours * 3600: continue
        if not (ev.get("a") and ev.get("h")): continue
        v = {b: p for b, p in v.items() if p[0] is not None and p[1] is not None}
        if v: keep[k] = v
    used = {k[0] for k in keep}
    data = {"updated": now.strftime("%b %d, %Y %H:%M UTC"), "source": "SharpAPI (DraftKings and FanDuel, 60 second delay)",
            "events": {e: events[e] for e in used},
            "props": [[k[0], k[1], k[2], k[3], v] for k, v in sorted(keep.items(), key=lambda kv: (events[kv[0][0]]["t"], kv[0][1], kv[0][2]))]}
    print(f"       {name} per market: {per_market}")
    empty = [m for m, d in per_market.items() if d["props"] == 0]
    if empty: print(f"[WARN] odds {name}: no props for {empty} (market name not recognised, or no lines posted yet)")
    if not data["props"]:
        print(f"[WARN] odds {name}: no upcoming player props came back. Keeping the previous {name} odds file."); return
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"odds_{name}.json").write_text(json.dumps(data, separators=(",", ":")))
    print(f"[ok]   odds {name}: {len(data['props'])} main-line props across {len(used)} games")

def run():
    key = os.environ.get("SHARPAPI_KEY", "").strip()
    if not key: print("[skip] odds: no SHARPAPI_KEY secret, leaving the old odds files alone."); return
    for name in LEAGUES:
        try: run_league(key, name)
        except Exception as e: print(f"[FAIL] odds {name}: {str(e)[:150]}")

if __name__ == "__main__": run()
