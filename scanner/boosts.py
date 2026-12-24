"""Suggested teammate boosts when someone is hurt.

Writes docs/data/boosts.json. Two rules, both ASSUMPTIONS, not fitted numbers:

1. NFL depth chart (nflverse weekly depth charts): when a starting RB, WR or TE is
   out, the next healthy players behind him on the depth chart get a volume bump
   (first in line the full amount, second in line half).
2. Star out (NBA, NHL): when a high-scoring player is out, every healthy teammate
   gets a small bump. NBA has no public depth chart, so there is no "backup" rule.

Each bump is scaled by how likely the player is to miss the game
(Out = 100%, Doubtful = 75%, Questionable / day-to-day = 25%).
Run after externals.py and the *_players.py scripts, because it reads their output.
"""
import io, json, re, pathlib, datetime, unicodedata
import pandas as pd, requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data"
DEPTH_URL = "https://github.com/nflverse/nflverse-data/releases/download/depth_charts/depth_charts_{season}.parquet"
TEAM_MAP = {"JAX": "JAC", "LA": "LAR", "OAK": "LV", "SD": "LAC", "STL": "LAR"}

# percent boost for the first / second healthy player behind an injured starter
NFL_RULES = {"RB": {"starter": 1, "pct": 10.0}, "TE": {"starter": 1, "pct": 8.0}, "WR": {"starter": 3, "pct": 7.0}}
NBA_STAR = {"min_pts": 24.0, "min_games": 10, "pct": 5.0}
# NBA rotation rule: who absorbs the minutes when a rotation player is out
NBA_ROT = {"min_mpg": 18.0, "min_without": 3, "shrink": 5, "cap": 15.0, "base": [8.0, 4.0], "full_mpg": 30.0}
NHL_STAR = {"min_ppg": 1.1, "min_games": 10, "pct": 4.0}


def nrm(t):
    t = unicodedata.normalize("NFD", str(t or ""))
    t = "".join(c for c in t if unicodedata.category(c) != "Mn").lower()
    t = re.sub(r"[.'’]", "", t).replace("-", " ")
    t = re.sub(r"\b(jr|sr|ii|iii|iv)\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def nkey(sp, name):
    """Name key used to match people across sources. The NHL box scores list "C. McDavid" while odds and
    injury lists use "Connor McDavid", so for NHL both sides are reduced to first initial + last word."""
    n = nrm(name)
    if sp == "nhl":
        t = n.split(" ")
        return t[0][:1] + " " + t[-1] if len(t) > 1 else n
    return n


def status_weight(status):
    s = str(status or "").lower()
    if re.search(r"out|reserve|suspen|unable|inactive|ir\b", s): return 1.0
    if "doubtful" in s: return 0.75
    if "questionable" in s or "day" in s: return 0.25
    return 0.0


def depth_boosts(depth, injuries):
    """depth: DataFrame (team, player_name, pos_abb, pos_rank) from the latest snapshot.
    injuries: {team: [{n,p,s,...}]}. Returns {team: [entry]}."""
    out = {}
    d = depth[depth["pos_abb"].isin(NFL_RULES)].copy()
    d["team"] = d["team"].map(lambda t: TEAM_MAP.get(t, t))
    for team, inj in injuries.items():
        t = d[d["team"] == team]
        if t.empty: continue
        weights = {nrm(e["n"]): status_weight(e["s"]) for e in inj}
        for e in inj:
            w = weights.get(nrm(e["n"]), 0)
            if w <= 0: continue
            row = t[t["player_name"].map(nrm) == nrm(e["n"])]
            if row.empty: continue
            pos, rank = row.iloc[0]["pos_abb"], int(row.iloc[0]["pos_rank"])
            rule = NFL_RULES[pos]
            if rank > rule["starter"]: continue  # a backup being out does not move anyone
            line = t[t["pos_abb"] == pos].sort_values("pos_rank")
            # healthy players ranked behind him, skipping anyone who is also likely out
            nxt = [r for r in line.itertuples() if int(r.pos_rank) > rank and weights.get(nrm(r.player_name), 0) < 0.75][:2]
            if not nxt: continue
            to = []
            for i, r in enumerate(nxt):
                base = rule["pct"] / (2 ** i)
                to.append({"n": r.player_name, "pct": round(base * w, 1),
                           "why": f"{'Next up' if i == 0 else 'Second in line'} at {pos} behind {e['n']} ({e['s']})"})
            out.setdefault(team, []).append({"kind": "depth", "n": e["n"], "p": pos, "s": e["s"], "w": w, "to": to})
    return out


def star_boosts(players, injuries, rule, stat_idx, per_game=False):
    """players: the {sport}_players.json dict. A star is a player whose season average in
    stat_idx clears the bar. Returns {team: [entry]} with one entry per star who is hurt."""
    out = {}
    team_games = {}
    for p in players["players"]:
        team_games[p["t"]] = max(team_games.get(p["t"], 0), p["g"])
    sp = players.get("sport") or ("nhl" if "shots_on_goal" in players.get("stats", []) else "nba")
    by = {}
    for p in players["players"]:
        k = (nkey(sp, p["n"]), p["t"])
        by[k] = None if k in by else p
    for team, inj in injuries.items():
        for e in inj:
            w = status_weight(e["s"])
            p = by.get((nkey(sp, e["n"]), team))
            if w <= 0 or not p or p["g"] < rule["min_games"]: continue
            v = p["s"][stat_idx]
            bar = rule.get("min_pts", rule.get("min_ppg"))
            if v is None or v < bar: continue
            # if he already missed over half the team's games, teammates' averages already reflect it
            missed = 1 - p["g"] / max(team_games.get(team, p["g"]), 1)
            scale = 0.5 if missed > 0.5 else 1.0
            pct = round(rule["pct"] * w * scale, 1)
            if pct <= 0: continue
            why = f"{e['n']} ({round(v, 1)} {'points' if not per_game else 'pts/game'}) is {e['s']}"
            if scale < 1: why += ", halved because he has missed most of the season already"
            out.setdefault(team, []).append({"kind": "star", "n": e["n"], "s": e["s"], "w": w, "pct": pct, "why": why, "except": []})
    return out


def rotation_boosts(players, injuries, rule=NBA_ROT):
    """NBA has no depth chart, so find who absorbs the minutes two ways.
    Measured: in team games the injured player missed, how much more did each teammate play than normal?
    The change is shrunk toward zero when there are few such games.
    Assumed (too few games without him): the two next-highest-minute teammates in his position group
    (guard / forward / center) get +8% and +4%, scaled down if he plays under 30 minutes a game.
    Returns {team: [entry]}, where entry["to"] lists the boosted teammates."""
    st = players["stats"]; mi = st.index("min")
    team_dates, by_team = {}, {}
    for p in players["players"]:
        by_team.setdefault(p["t"], []).append(p)
        team_dates.setdefault(p["t"], set()).update(g[0] for g in p["gl"])
    out = {}
    for team, inj in injuries.items():
        mates = by_team.get(team, [])
        names = {nkey("nba", e["n"]): status_weight(e["s"]) for e in inj}
        for e in inj:
            w = status_weight(e["s"])
            x = next((p for p in mates if nkey("nba", p["n"]) == nkey("nba", e["n"])), None)
            if w <= 0 or not x or not x["gl"] or x["s"][mi] is None or x["s"][mi] < rule["min_mpg"]: continue
            xd = {g[0] for g in x["gl"]}
            absent = {d for d in team_dates[team] if d >= x["gl"][0][0] and d not in xd}
            to = []
            for y in mates:
                if y is x or names.get(nkey("nba", y["n"]), 0) >= 0.75: continue
                rows = [g for g in y["gl"] if g[2][mi] is not None and g[2][mi] >= 10]
                wo = [g[2][mi] for g in rows if g[0] in absent]
                wi = [g[2][mi] for g in rows if g[0] not in absent]
                if len(wo) >= rule["min_without"] and len(wi) >= 5:
                    delta = (sum(wo) / len(wo)) / (sum(wi) / len(wi)) - 1
                    pct = max(0.0, min(rule["cap"], delta * 100 * len(wo) / (len(wo) + rule["shrink"])))
                    why = f"With {e['n']} out he averaged {sum(wo)/len(wo):.0f} min vs {sum(wi)/len(wi):.0f} otherwise ({len(wo)} games)"
                    if pct >= 3: to.append({"n": y["n"], "pct": round(pct * w, 1), "why": f"{why} ({e['s']})", "src": "measured"})
            measured = {t["n"] for t in to}
            grp = x["p"][:1] if x["p"] else ""
            bench = sorted([y for y in mates if y is not x and y["n"] not in measured and y["p"][:1] == grp
                            and names.get(nkey("nba", y["n"]), 0) < 0.75 and y["s"][mi] is not None and y["s"][mi] < x["s"][mi]
                            and not len([g for g in y["gl"] if g[0] in absent and (g[2][mi] or 0) >= 10]) >= rule["min_without"]],
                           key=lambda y: -y["s"][mi])[:2]
            scale = min(1.0, x["s"][mi] / rule["full_mpg"])
            for i, y in enumerate(bench):
                to.append({"n": y["n"], "pct": round(rule["base"][i] * scale * w, 1),
                           "why": f"Next up in the {grp} group behind {e['n']} ({e['s']}), an assumed rotation bump", "src": "assumed"})
            if to: out.setdefault(team, []).append({"kind": "depth", "n": e["n"], "s": e["s"], "w": w, "to": to})
    return out


def load(path):
    try:
        return json.loads(pathlib.Path(path).read_text())
    except Exception:
        return None


def latest_depth():
    year = datetime.date.today().year
    for season in (year, year - 1):
        r = requests.get(DEPTH_URL.format(season=season), timeout=120)
        if r.ok:
            df = pd.read_parquet(io.BytesIO(r.content))
            return df[df["dt"] == df["dt"].max()]
    raise RuntimeError("no depth chart file")


def run():
    ext = load(OUT / "externals.json")
    if not ext:
        print("[skip] boosts: no externals.json"); return
    sports = {}
    inj = lambda sp: (ext["sports"].get(sp) or {}).get("injuries") or {}
    try:
        b = depth_boosts(latest_depth(), inj("nfl"))
        sports["nfl"] = b
        print(f"[ok]   boosts nfl: {sum(len(v) for v in b.values())} depth-chart cases on {len(b)} teams")
    except Exception as e:
        print(f"[WARN] boosts nfl: {e}")
    nba = load(OUT / "nba_players.json")
    if nba:
        b = star_boosts(nba, inj("nba"), NBA_STAR, nba["stats"].index("pts"))
        r = rotation_boosts(nba, inj("nba"))
        for team, ents in r.items():          # a teammate with his own rotation bump does not also get the star bump
            for ent in ents:
                for s in b.get(team, []):
                    if s["n"] == ent["n"]: s["except"] = [t["n"] for t in ent["to"]]
        for team, ents in r.items(): b.setdefault(team, []).extend(ents)
        sports["nba"] = b
        print(f"[ok]   boosts nba: {sum(len(v) for v in b.values())} cases ({sum(len(v) for v in r.values())} rotation, {sum(1 for t in r.values() for e in t for x in e['to'] if x['src']=='measured')} measured bumps)")
    nhl = load(OUT / "nhl_players.json")
    if nhl:
        b = star_boosts(nhl, inj("nhl"), NHL_STAR, nhl["stats"].index("points"), per_game=True)
        sports["nhl"] = b
        print(f"[ok]   boosts nhl: {sum(len(v) for v in b.values())} star-out cases")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "boosts.json").write_text(json.dumps({
        "updated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "sports": sports}, separators=(",", ":")))


if __name__ == "__main__":
    run()
