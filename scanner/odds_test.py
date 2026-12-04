#!/usr/bin/env python3
"""One-time check of the SharpAPI free key: does it return NBA player props, from which books, and in what shape?
Makes a handful of requests, prints a summary to the log, and never prints the key."""
import os, sys, time, json, collections
import requests

BASE = "https://api.sharpapi.io/api/v1/odds"
SHOWN = ("x-ratelimit-limit", "x-ratelimit-remaining", "x-data-delay")

def rows_of(body):
    if isinstance(body, list): return body
    if isinstance(body, dict):
        for k in ("data", "odds", "results"):
            if isinstance(body.get(k), list): return body[k]
    return []

def summarize(rows):
    """Plain-language summary of odds rows (pure function, tested without network)."""
    out = {"rows": len(rows)}
    out["books"] = dict(collections.Counter(r.get("sportsbook") for r in rows))
    out["markets"] = dict(collections.Counter(r.get("market_type") for r in rows))
    out["games"] = len({r.get("event_id") for r in rows})
    out["players"] = len({r.get("player_name") for r in rows if r.get("player_name")})
    out["alt_lines"] = sum(1 for r in rows if r.get("is_alternate_line"))
    return out

def sample(rows, n=6):
    lines = []
    for r in rows[:n]:
        lines.append("   {player} | {market} | {side} {line} | {odds} | {book} | {away} at {home} | {start}".format(
            player=r.get("player_name") or "-", market=r.get("market_type"), side=r.get("selection"), line=r.get("line"),
            odds=r.get("odds_american"), book=r.get("sportsbook"), away=r.get("away_team"), home=r.get("home_team"),
            start=str(r.get("event_start_time"))[:16]))
    return "\n".join(lines)

def call(key, label, params):
    print(f"\n=== {label}: {params}")
    try:
        r = requests.get(BASE, params=params, headers={"X-API-Key": key}, timeout=45)
    except Exception as e:
        print(f"   request failed: {str(e)[:120]}"); return None
    info = {h: r.headers.get(h) for h in SHOWN if r.headers.get(h) is not None}
    print(f"   HTTP {r.status_code}  {info}")
    try: body = r.json()
    except Exception: print("   (response was not JSON)", r.text[:200]); return None
    if r.status_code != 200:
        err = body.get("error", body) if isinstance(body, dict) else body
        print("   error:", json.dumps(err)[:600]); return None
    rows = rows_of(body)
    pg = body.get("pagination") if isinstance(body, dict) else None
    s = summarize(rows)
    print(f"   rows: {s['rows']}  games: {s['games']}  players: {s['players']}  alternate lines: {s['alt_lines']}")
    print(f"   books: {s['books']}")
    print(f"   markets: {dict(list(s['markets'].items())[:12])}")
    if pg: print(f"   pagination: {json.dumps(pg)[:200]}")
    if rows: print("   sample rows (player | market | side line | odds | book | game | start):\n" + sample(rows))
    return rows

def main():
    key = os.environ.get("SHARPAPI_KEY", "").strip()
    if not key:
        print("[FAIL] odds_test: the SHARPAPI_KEY secret is empty or not passed to the workflow."); sys.exit(1)
    print(f"key present: yes (length {len(key)}, starts with '{key[:8]}...')")
    call(key, "1. NBA main markets", {"league": "nba", "market": "main", "limit": 20}); time.sleep(6)
    props = call(key, "2. NBA player props, any book", {"league": "nba", "market": "props", "limit": 200}); time.sleep(6)
    call(key, "3. NBA player points, DraftKings", {"league": "nba", "market": "player_points", "sportsbook": "draftkings", "limit": 50}); time.sleep(6)
    call(key, "4. NBA player points, FanDuel", {"league": "nba", "market": "player_points", "sportsbook": "fanduel", "limit": 50})
    print("\n[ok]   odds_test finished. Paste everything above this line back to Claude.")

if __name__ == "__main__": main()
