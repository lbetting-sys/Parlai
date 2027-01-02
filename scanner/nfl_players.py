#!/usr/bin/env python3
"""Builds docs/data/nfl_players.json: season, last-5 and last-3 game averages for QB/RB/WR/TE/K.
Source: nflverse weekly player stats (open data, one parquet file per season)."""
import io, json, pathlib, datetime
import pandas as pd, requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data"
UA = "LineScannerPersonal/1.0 (personal project)"
URL = "https://github.com/nflverse/nflverse-data/releases/download/stats_player/stats_player_week_{season}.parquet"
# (key, label, column in the nflverse file)
STATS = [("att", "Pass attempts", "attempts"), ("cmp", "Completions", "completions"),
         ("pyd", "Passing yards", "passing_yards"), ("ptd", "Passing TDs", "passing_tds"),
         ("int", "Interceptions", "passing_interceptions"), ("car", "Rush attempts", "carries"),
         ("ryd", "Rushing yards", "rushing_yards"), ("rtd", "Rushing TDs", "rushing_tds"),
         ("tgt", "Targets", "targets"), ("rec", "Receptions", "receptions"),
         ("cyd", "Receiving yards", "receiving_yards"), ("ctd", "Receiving TDs", "receiving_tds"),
         ("fgm", "Field goals made", "fg_made"), ("fga", "Field goals attempted", "fg_att"),
         ("xpm", "Extra points made", "pat_made"),
         ("fp", "Fantasy points (standard)", "fantasy_points"), ("ppr", "Fantasy points (PPR)", "fantasy_points_ppr")]
COMBOS = [("Rushing + receiving yards", ["ryd", "cyd"]), ("Passing + rushing yards", ["pyd", "ryd"]),
          ("Rushing + receiving TDs", ["rtd", "ctd"])]
TEAM_MAP = {"JAX": "JAC", "LA": "LAR", "OAK": "LV", "SD": "LAC", "STL": "LAR"}
POS_MAP = {"QB": "QB", "RB": "RB", "FB": "RB", "WR": "WR", "TE": "TE", "K": "K"}
REQUIRED = ["player_id", "player_display_name", "position", "team", "week"] + [c for _, _, c in STATS]
STALE_WEEKS = 4   # hide players whose last game is more than this many weeks before the newest data

def season_now(today=None):
    t = today or datetime.date.today()
    return t.year if t.month >= 9 else t.year - 1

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

def gamelog(g):
    """Every game this season: ["Wk N", opponent code, [stat values in STATS order]]."""
    n = len(g)
    mat = [pd.to_numeric(g[col], errors="coerce").tolist() for _, _, col in STATS]
    opps = g["opponent_team"].astype(str).tolist() if "opponent_team" in g.columns else [""] * n
    weeks = g["week"].astype(int).tolist()
    return [[f"Wk {weeks[i]}", TEAM_MAP.get(opps[i], opps[i]),
             [num(m[i]) for m in mat]] for i in range(n)]

def qualifying(g):
    """Skill players only count games where they had a touch or a target or threw a pass; kickers always count."""
    if str(g.iloc[-1]["position"]) == "K": return g
    use = sum(pd.to_numeric(g[c], errors="coerce").fillna(0) for c in ("attempts", "carries", "targets") if c in g.columns)
    q = g[use > 0] if not isinstance(use, int) else g
    return q if len(q) else g

def build(df, season):
    missing = [c for c in REQUIRED if c not in df.columns]
    if missing: raise RuntimeError(f"missing columns {missing}. Columns available: {list(df.columns)[:40]}")
    d = df[df["position"].isin(POS_MAP)].copy()
    if "season_type" in d.columns: d = d[d["season_type"].isin(["REG", "POST"])]
    d["week"] = pd.to_numeric(d["week"], errors="coerce"); d = d.dropna(subset=["week"])
    newest = int(d["week"].max()); players = []
    for _, g in d.sort_values("week").groupby("player_id"):
        last = g.iloc[-1]; q = qualifying(g)
        if newest - int(last["week"]) > STALE_WEEKS: continue
        team = str(last["team"]); pos = str(last["position"])
        players.append({"n": str(last["player_display_name"]), "t": TEAM_MAP.get(team, team), "p": pos,
                        "dp": POS_MAP[pos], "g": int(len(g)), "d": f"Wk {int(last['week'])}",
                        "s": avgs(q), "l5": avgs(q.tail(5)), "l3": avgs(q.tail(3)), "gl": gamelog(g)})
    players.sort(key=lambda p: p["n"])
    return {"updated": datetime.datetime.now(datetime.timezone.utc).strftime("%b %d, %Y %H:%M UTC"),
            "season": season, "newest_week": newest,
            "stats": [k for k, _, _ in STATS], "labels": [l for _, l, _ in STATS],
            "combos": [{"l": l, "k": ks} for l, ks in COMBOS], "players": players}

def run():
    season = season_now(); url = URL.format(season=season)
    r = requests.get(url, headers={"User-Agent": UA}, timeout=120, allow_redirects=True)
    r.raise_for_status()
    data = build(pd.read_parquet(io.BytesIO(r.content)), season)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "nfl_players.json").write_text(json.dumps(data, separators=(",", ":")))
    print(f"[ok]   nfl_players: {len(data['players'])} players, season {season}, through week {data['newest_week']}")

if __name__ == "__main__": run()
