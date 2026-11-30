#!/usr/bin/env python3
"""Game context for the site: upcoming games (home/away, venue, indoor, weather, DraftKings line via ESPN)
and injury lists for NFL, NBA and NHL. Writes docs/data/externals.json.
Sources: ESPN's public scoreboard and injuries JSON, plus Open-Meteo forecasts for outdoor NFL games."""
import json, pathlib, datetime, time
from zoneinfo import ZoneInfo
import requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data"
UA = {"User-Agent": "LineScannerPersonal/1.0 (personal project)"}
ESPN = "https://site.api.espn.com/apis/site/v2/sports/{path}/{what}"
PATHS = {"nfl": "football/nfl", "nba": "basketball/nba", "nhl": "hockey/nhl"}
# ESPN team codes -> the codes the site uses
MAPS = {
    "nfl": {"JAX": "JAC", "WSH": "WAS", "LA": "LAR"},
    "nba": {"GS": "GSW", "NY": "NYK", "SA": "SAS", "NO": "NOR", "UTAH": "UTH", "PHX": "PHO", "WSH": "WAS", "BRK": "BKN"},
    "nhl": {"TB": "TBL", "LA": "LAK", "NJ": "NJD", "SJ": "SJS", "UTAH": "UTA", "LV": "VGK"},
}
# approximate stadium locations (site team codes), used only for NFL weather
NFL_COORDS = {"ARI": (33.53, -112.26), "ATL": (33.76, -84.40), "BAL": (39.28, -76.62), "BUF": (42.77, -78.79),
    "CAR": (35.23, -80.85), "CHI": (41.86, -87.62), "CIN": (39.10, -84.52), "CLE": (41.51, -81.70),
    "DAL": (32.75, -97.09), "DEN": (39.74, -105.02), "DET": (42.34, -83.05), "GB": (44.50, -88.06),
    "HOU": (29.68, -95.41), "IND": (39.76, -86.16), "JAC": (30.32, -81.64), "KC": (39.05, -94.48),
    "LAC": (33.95, -118.34), "LAR": (33.95, -118.34), "LV": (36.09, -115.18), "MIA": (25.96, -80.24),
    "MIN": (44.97, -93.26), "NE": (42.09, -71.26), "NO": (29.95, -90.08), "NYG": (40.81, -74.07),
    "NYJ": (40.81, -74.07), "PHI": (39.90, -75.17), "PIT": (40.45, -80.02), "SEA": (47.60, -122.33),
    "SF": (37.40, -121.97), "TB": (27.98, -82.50), "TEN": (36.17, -86.77), "WAS": (38.91, -76.86)}
SEVERITY = {"out": 0, "injured reserve": 0, "doubtful": 1, "questionable": 2, "day-to-day": 3}

def code(sp, abbr):
    abbr = str(abbr or "").upper()
    return MAPS[sp].get(abbr, abbr)

def get_json(url, params=None):
    last = None
    for _ in range(3):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=40); r.raise_for_status(); return r.json()
        except Exception as e:
            last = e; time.sleep(2)
    raise last

def parse_games(sp, data):
    games = []
    for ev in data.get("events", []):
        comp = (ev.get("competitions") or [{}])[0]
        state = ((ev.get("status") or {}).get("type") or {}).get("state", "")
        if state == "post": continue
        side = {c.get("homeAway"): c for c in comp.get("competitors", [])}
        if "home" not in side or "away" not in side: continue
        venue = comp.get("venue") or {}; addr = venue.get("address") or {}
        g = {"id": str(ev.get("id")), "t": ev.get("date") or comp.get("date"), "st": state,
             "a": code(sp, side["away"]["team"].get("abbreviation")), "h": code(sp, side["home"]["team"].get("abbreviation")),
             "v": venue.get("fullName", ""), "ci": ", ".join(x for x in (addr.get("city"), addr.get("state")) if x),
             "ind": bool(venue.get("indoor")), "ns": bool(comp.get("neutralSite"))}
        w = ev.get("weather") or comp.get("weather")
        if w and (w.get("displayValue") or w.get("temperature") is not None):
            g["w"] = {"txt": w.get("displayValue", ""), "temp": w.get("temperature")}
        odds = (comp.get("odds") or [None])[0]
        if odds and (odds.get("details") or odds.get("overUnder") is not None):
            g["o"] = {"p": (odds.get("provider") or {}).get("name", ""), "d": odds.get("details", ""), "ou": odds.get("overUnder")}
        games.append(g)
    return games

def parse_injuries(sp, data):
    out = {}
    for team in data.get("injuries", []):
        for it in team.get("injuries", []):
            status = str(it.get("status", ""))
            if not status or status.lower() == "active": continue
            ath = it.get("athlete") or {}
            abbr = (ath.get("team") or {}).get("abbreviation")
            if not abbr or not ath.get("displayName"): continue
            e = {"n": ath["displayName"], "p": (ath.get("position") or {}).get("abbreviation", ""), "s": status,
                 "c": str(it.get("shortComment", ""))[:170], "d": str(it.get("date", ""))[:10]}
            ret = (it.get("details") or {}).get("returnDate")
            if ret: e["r"] = ret
            out.setdefault(code(sp, abbr), []).append(e)
    for lst in out.values():
        lst.sort(key=lambda e: (SEVERITY.get(e["s"].lower(), 4), e["n"]))
    return out

def pick_hour(times, when):
    """times: Open-Meteo UTC hour strings; when: aware datetime. Returns index of nearest hour, or None if out of range."""
    best, bi = None, None
    for i, t in enumerate(times):
        d = datetime.datetime.fromisoformat(t).replace(tzinfo=datetime.timezone.utc)
        gap = abs((d - when).total_seconds())
        if best is None or gap < best: best, bi = gap, i
    return bi if best is not None and best <= 3600 * 2 else None

def add_weather(games, cache):
    n = 0
    for g in games:
        if g["ind"] or g["ns"] or g["h"] not in NFL_COORDS or not g.get("t"): continue
        when = datetime.datetime.fromisoformat(g["t"].replace("Z", "+00:00"))
        if (when - datetime.datetime.now(datetime.timezone.utc)).days > 6: continue
        lat, lon = NFL_COORDS[g["h"]]
        key = (lat, lon)
        if key not in cache:
            try:
                cache[key] = get_json("https://api.open-meteo.com/v1/forecast", {
                    "latitude": lat, "longitude": lon, "timezone": "UTC", "forecast_days": 8,
                    "hourly": "temperature_2m,wind_speed_10m,wind_gusts_10m,precipitation_probability",
                    "temperature_unit": "fahrenheit", "wind_speed_unit": "mph"}).get("hourly", {})
            except Exception as e:
                print(f"       weather {g['h']}: {str(e)[:80]}"); cache[key] = {}
        h = cache[key]; i = pick_hour(h.get("time", []), when) if h else None
        if i is None: continue
        g["wx"] = {"temp": h["temperature_2m"][i], "wind": h["wind_speed_10m"][i],
                   "gust": h["wind_gusts_10m"][i], "pop": h["precipitation_probability"][i]}; n += 1
    return n

def dates_for(sp):
    today = datetime.datetime.now(ZoneInfo("America/New_York")).date()
    if sp == "nfl":   # ESPN's default NFL view is only the current week, so ask for the next nine days instead
        return [f"{today:%Y%m%d}-{today + datetime.timedelta(days=9):%Y%m%d}", None]
    return [(today + datetime.timedelta(days=i)).strftime("%Y%m%d") for i in range(3)]

def run():
    path = OUT / "externals.json"
    try: old = json.loads(path.read_text()).get("sports", {})
    except Exception: old = {}
    res, cache = {}, {}
    for sp, pth in PATHS.items():
        try:
            games, seen = [], set()
            for d in dates_for(sp):
                params = {"dates": d, "limit": 100} if d else None
                try: data = get_json(ESPN.format(path=pth, what="scoreboard"), params)
                except Exception as e:
                    if d and sp == "nfl": print(f"       nfl date-range request failed ({str(e)[:60]}), using current week only"); continue
                    raise
                for g in parse_games(sp, data):
                    if g["id"] not in seen: seen.add(g["id"]); games.append(g)
            games.sort(key=lambda g: g.get("t") or "")
            inj = parse_injuries(sp, get_json(ESPN.format(path=pth, what="injuries")))
            nw = add_weather(games, cache) if sp == "nfl" else 0
            res[sp] = {"games": games, "injuries": inj}
            print(f"[ok]   externals {sp}: {len(games)} upcoming games, injuries listed for {len(inj)} teams ({sum(map(len, inj.values()))} players), forecasts for {nw} games")
        except Exception as e:
            print(f"[FAIL] externals {sp}: {str(e)[:150]}")
            if sp in old: res[sp] = old[sp]; print(f"       keeping previous {sp} data")
    if not res: raise RuntimeError("no sport could be read")
    OUT.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"updated": datetime.datetime.now(datetime.timezone.utc).strftime("%b %d, %Y %H:%M UTC"), "sports": res}, separators=(",", ":")))

if __name__ == "__main__": run()
