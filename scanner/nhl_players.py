#!/usr/bin/env python3
"""Builds docs/data/nhl_players.json: season, last-10 and last-5 averages for every NHL skater.
Source: SportsDataverse's NHL player box-score release (built from NHL game data), one file per season."""
import io, json, pathlib, datetime
import pandas as pd, requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data"
UA = "LineScannerPersonal/1.0 (personal project)"
URL = "https://github.com/sportsdataverse/sportsdataverse-data/releases/download/nhl_player_boxscores/player_box_{season}.parquet"
# (label, short label, column)
STATS = [("Shots on goal", "SOG", "shots_on_goal"), ("Points", "pts", "points"), ("Goals", "G", "goals"),
         ("Assists", "A", "assists"), ("Hits", "hits", "hits"), ("Blocked shots", "blk", "blocked_shots"),
         ("Penalty minutes", "pim", "pim"), ("Power-play goals", "PPG", "power_play_goals"),
         ("Plus/minus", "+/-", "plus_minus"), ("Time on ice (min)", "TOI", "_toi")]
POS_MAP = {"C": "C", "L": "LW", "R": "RW", "D": "D"}
REQUIRED = ["player_id", "player_name", "team_abbrev", "position", "game_date", "toi"] + [c for _, _, c in STATS if not c.startswith("_")]
STALE_DAYS = 21   # hide players with no game in the last three weeks (injured or sent down)

def season_now(today=None):
    t = today or datetime.date.today()
    return t.year + 1 if t.month >= 9 else t.year   # the 2026-27 season is "2027" in this data

def toi_minutes(v):
    try:
        m, s = str(v).split(":"); return int(m) + int(s) / 60
    except Exception:
        return float("nan")

def avgs(g):
    out = []
    for _, _, col in STATS:
        v = pd.to_numeric(g[col], errors="coerce").mean()
        out.append(None if pd.isna(v) else round(float(v), 1))
    return out

def num(v):
    """Compact JSON number: None for missing, whole numbers without '.0', otherwise one decimal."""
    if v is None or v != v: return None
    v = round(float(v), 1)
    return int(v) if v.is_integer() else v

def gamelog(g, opp_of):
    """Every game this season: [date, opponent code, [stat values in STATS order]]."""
    n = len(g)
    mat = [pd.to_numeric(g[col], errors="coerce").tolist() for _, _, col in STATS]
    dates = g["_date"].dt.strftime("%Y-%m-%d").tolist()
    gids = g["game_id"].tolist() if "game_id" in g.columns else [None] * n
    opps = [opp_of.get((gid, t), "") for gid, t in zip(gids, g["team_abbrev"])]
    return [[dates[i], opps[i], [num(m[i]) for m in mat]] for i in range(n)]

MIN_TOI = 5.0   # games under five minutes on the ice (injury exit) stay in the game log but not in the averages

def qualifying(g):
    q = g[g["_toi"] >= MIN_TOI]
    return q if len(q) else g

def build(df, season):
    missing = [c for c in REQUIRED if c not in df.columns]
    if missing: raise RuntimeError(f"missing columns {missing}. Columns available: {list(df.columns)[:40]}")
    opp_of = {}   # the data has no opponent column: it is the other team in the same game
    if "game_id" in df.columns:
        for gid, teams in df.groupby("game_id")["team_abbrev"].unique().items():
            for t in teams:
                other = [x for x in teams if x != t]
                if other: opp_of[(gid, t)] = str(other[0])
    d = df[df["position"].isin(POS_MAP)].copy()
    d["_toi"] = d["toi"].map(toi_minutes)
    d = d[d["_toi"] > 0]
    d["_date"] = pd.to_datetime(d["game_date"], errors="coerce"); d = d.dropna(subset=["_date"])
    newest = d["_date"].max(); players = []
    for _, g in d.sort_values("_date").groupby("player_id"):
        last = g.iloc[-1]; q = qualifying(g)
        if (newest - last["_date"]).days > STALE_DAYS: continue
        pos = str(last["position"])
        players.append({"n": str(last["player_name"]), "t": str(last["team_abbrev"]), "p": pos, "dp": POS_MAP[pos],
                        "g": int(len(g)), "d": last["_date"].strftime("%Y-%m-%d"), "sn": last.get("sweater_number"),
                        "s": avgs(q), "l10": avgs(q.tail(10)), "l5": avgs(q.tail(5)), "gl": gamelog(g, opp_of)})
    seen = {}
    for p in players: seen[(p["n"], p["t"])] = seen.get((p["n"], p["t"]), 0) + 1
    for p in players:        # two players can share "initial + last name" on one team: add the sweater number
        if seen[(p["n"], p["t"])] > 1: p["n"] = f"{p['n']} #{int(p['sn']) if pd.notna(p['sn']) else '?'}"
        p.pop("sn", None)
    players.sort(key=lambda p: p["n"])
    return {"updated": datetime.datetime.now(datetime.timezone.utc).strftime("%b %d, %Y %H:%M UTC"),
            "season": season, "stats": [c for _, _, c in STATS], "labels": [l for l, _, _ in STATS],
            "short": [s for _, s, _ in STATS], "combos": [], "players": players}

def run():
    season = season_now(); url = URL.format(season=season)
    r = requests.get(url, headers={"User-Agent": UA}, timeout=120, allow_redirects=True)
    r.raise_for_status()
    data = build(pd.read_parquet(io.BytesIO(r.content)), season)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "nhl_players.json").write_text(json.dumps(data, separators=(",", ":")))
    print(f"[ok]   nhl_players: {len(data['players'])} skaters, season {season}, newest game in data {max(p['d'] for p in data['players'])}")

if __name__ == "__main__": run()
