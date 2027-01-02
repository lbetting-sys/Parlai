#!/usr/bin/env python3
"""Builds docs/data/nba_players.json: every NBA player's season, last-10 and last-5 averages.
Source: the open SportsDataverse player box-score release (ESPN-derived), one file per season."""
import io, json, pathlib, subprocess, sys, datetime
import pandas as pd, requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data"
UA = "LineScannerPersonal/1.0 (personal project)"
URL = "https://github.com/sportsdataverse/sportsdataverse-data/releases/download/espn_nba_player_boxscores/player_box_{season}.parquet"
STATS = ["pts", "reb", "ast", "tpm", "stl", "blk", "to", "min"]
COLS = {
    "id": ["athlete_id", "player_id"],
    "name": ["athlete_display_name", "player_name", "athlete_name", "display_name"],
    "team": ["team_abbreviation", "team_abbr"],
    "pos": ["athlete_position_abbreviation", "position_abbreviation", "athlete_position", "position"],
    "date": ["game_date", "date"],
    "min": ["minutes", "min"],
    "pts": ["points", "pts"], "reb": ["rebounds", "reb"], "ast": ["assists", "ast"],
    "tpm": ["three_point_field_goals_made", "fg3m", "three_pointers_made"],
    "stl": ["steals", "stl"], "blk": ["blocks", "blk"], "to": ["turnovers", "to"],
    "dnp": ["did_not_play"],
    "opp": ["opponent_team_abbreviation", "opponent_abbreviation", "opp_team_abbreviation"],
}
REQUIRED = ["name", "team", "date", "pts", "reb", "ast"]
TEAM_MAP = {"GS": "GSW", "NY": "NYK", "SA": "SAS", "NO": "NOR", "UTAH": "UTH", "PHX": "PHO", "WSH": "WAS", "BRK": "BKN"}
POS_MAP = {"PG": "PG", "SG": "SG", "SF": "SF", "PF": "PF", "C": "C", "G": "PG", "F": "SF", "GF": "SG", "G-F": "SG", "FC": "PF", "F-C": "PF"}

def season_now(today=None):
    t = today or datetime.date.today()
    return t.year + 1 if t.month >= 10 else t.year

def resolve(df):
    low = {c.lower(): c for c in df.columns}
    return {k: next((low[c] for c in cands if c in low), None) for k, cands in COLS.items()}

def avgs(g, cols):
    out = []
    for s in STATS:
        v = pd.to_numeric(g[cols[s]], errors="coerce").mean() if cols.get(s) else float("nan")
        out.append(None if pd.isna(v) else round(float(v), 1))
    return out

def num(v):
    """Compact JSON number: None for missing, whole numbers without '.0', otherwise one decimal."""
    if v is None or v != v: return None
    v = round(float(v), 1)
    return int(v) if v.is_integer() else v

def gamelog(g, cols):
    """Every game this season: [date, opponent code, [stat values in STATS order]]."""
    n = len(g)
    mat = [pd.to_numeric(g[cols[s]], errors="coerce").tolist() if cols.get(s) else [None] * n for s in STATS]
    opps = g[cols["opp"]].astype(str).str.upper().tolist() if cols.get("opp") else [""] * n
    dates = g["_date"].dt.strftime("%Y-%m-%d").tolist()
    return [[dates[i], TEAM_MAP.get(opps[i], opps[i]),
             [num(m[i]) for m in mat]] for i in range(n)]

MIN_PLAYED = 10   # games where he played fewer minutes (injury exit, garbage time) stay in the game log but not in the averages

def qualifying(g, cols):
    """The games that count toward averages and recent form."""
    if not cols["min"]: return g
    q = g[pd.to_numeric(g[cols["min"]], errors="coerce").fillna(0) >= MIN_PLAYED]
    return q if len(q) else g

def build(df, season):
    cols = resolve(df)
    missing = [k for k in REQUIRED if not cols[k]]
    if missing:
        raise RuntimeError(f"missing columns for {missing}. Columns available: {list(df.columns)[:40]}")
    d = df.copy()
    d["_date"] = pd.to_datetime(d[cols["date"]], errors="coerce")
    d = d.dropna(subset=["_date"])
    if cols["dnp"]: d = d[~d[cols["dnp"]].fillna(False).astype(bool)]
    if cols["min"]: d = d[pd.to_numeric(d[cols["min"]], errors="coerce").fillna(0) > 0]
    key = cols["id"] or cols["name"]
    newest = d["_date"].max(); players = []
    for _, g in d.sort_values("_date").groupby(key):
        last = g.iloc[-1]; q = qualifying(g, cols)
        if (newest - last["_date"]).days > 30: continue
        team = str(last[cols["team"]]).upper(); pos = str(last[cols["pos"]]).upper() if cols["pos"] else ""
        players.append({"n": str(last[cols["name"]]), "t": TEAM_MAP.get(team, team), "p": pos,
                        "dp": POS_MAP.get(pos), "g": int(len(g)), "d": last["_date"].strftime("%Y-%m-%d"),
                        "s": avgs(q, cols), "l10": avgs(q.tail(10), cols), "l5": avgs(q.tail(5), cols), "gl": gamelog(g, cols)})
    players.sort(key=lambda p: p["n"])
    return {"updated": datetime.datetime.now(datetime.timezone.utc).strftime("%b %d, %Y %H:%M UTC"),
            "season": season, "stats": STATS, "players": players}

def read_parquet(content):
    try: return pd.read_parquet(io.BytesIO(content))
    except ImportError:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "pyarrow"])
        return pd.read_parquet(io.BytesIO(content))

def run():
    season = season_now(); url = URL.format(season=season)
    r = requests.get(url, headers={"User-Agent": UA}, timeout=120)
    r.raise_for_status()
    data = build(read_parquet(r.content), season)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "nba_players.json").write_text(json.dumps(data, separators=(",", ":")))
    print(f"[ok]   nba_players: {len(data['players'])} players, season {season}, newest game in data {max(p['d'] for p in data['players'])}")

if __name__ == "__main__": run()
