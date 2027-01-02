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


def status_weight(status, comment=""):
    """Chance the player misses the game. ESPN often lists "Day-To-Day" while the note says doubtful or ruled out, so the note decides in that case."""
    s = str(status or "").lower(); c = str(comment or "").lower()
    if re.search(r"out|reserve|suspen|unable|inactive|ir\b", s): return 1.0
    if "doubtful" in s: return 0.75
    if "questionable" in s: return 0.4
    if "probable" in s: return 0.1
    if "day" in s:
        if re.search(r"ruled out|will not play|won't play|will miss|out for|inactive", c): return 1.0
        if "doubtful" in c: return 0.75
        if "questionable" in c: return 0.4
        if re.search(r"probable|expected to play|will play|available|cleared", c): return 0.1
        return 0.3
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
        weights = {nrm(e["n"]): status_weight(e["s"], e.get("c")) for e in inj}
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
            w = status_weight(e["s"], e.get("c"))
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


NBA_VAC = {"min_out_mpg": 8.0, "min_recv_mpg": 8.0, "cap_mpg": 38.0, "cap_mult": 1.5, "cap_add": 8.0,
           "same": 1.0, "other": 0.5, "max_pct": 35.0, "min_pct": 3.0}


def vacancy_boosts(players, injuries, rule=NBA_VAC):
    """NBA has no depth chart, so treat the whole rotation at once.
    Every hurt rotation player frees up minutes (his minutes x the chance he misses the game). Those minutes go to
    healthy teammates in proportion to their own minutes, with teammates in the same position group (guard, forward,
    center) getting twice the share. Nobody is pushed past 38 minutes or 1.5x his normal, so with many players out
    the leftover minutes go to the deep bench. A teammate's boost is his projected minutes against his last-10-game
    minutes. Minutes a player was already missing during those 10 games are already in the teammates' recent numbers,
    so only the new part of an absence counts (out for all of the last 10 = no boost; out for the first time = full).
    Minutes only: no extra usage bump."""
    st = players["stats"]; mi = st.index("min")
    by_team, dates = {}, {}
    for p in players["players"]:
        by_team.setdefault(p["t"], []).append(p)
        dates.setdefault(p["t"], set()).update(g[0] for g in p["gl"])
    out = {}
    mpg = lambda p: p["s"][mi] or 0.0
    def recent_absence(p):
        """Share of the team's last 10 games that this player missed."""
        last10 = sorted(dates.get(p["t"], ()))[-10:]
        if not last10: return 0.0
        mine = {g[0] for g in p["gl"]}
        return sum(d not in mine for d in last10) / len(last10)
    for team, inj in injuries.items():
        mates = by_team.get(team, [])
        wts = {nkey("nba", e["n"]): status_weight(e["s"], e.get("c")) for e in inj}
        w_of = lambda p: wts.get(nkey("nba", p["n"]), 0.0)
        outs = [(p, w_of(p)) for p in mates if w_of(p) >= 0.25 and mpg(p) >= rule["min_out_mpg"]]
        if not outs: continue
        gains = {}
        for i, wi in outs:
            vac = max(0.0, wi - recent_absence(i)) * mpg(i)
            if vac <= 0: continue
            recs = [j for j in mates if j is not i and w_of(j) < 0.75 and mpg(j) >= rule["min_recv_mpg"] and j["g"] >= 5]
            wt = [mpg(j) * (1 - w_of(j)) * (rule["same"] if j["p"][:1] == i["p"][:1] else rule["other"]) for j in recs]
            tot = sum(wt) or 1.0
            for j, x in zip(recs, wt): gains[j["n"]] = gains.get(j["n"], 0.0) + vac * x / tot
        freed = sum(max(0.0, w - recent_absence(p)) * mpg(p) for p, w in outs)
        names = ", ".join(f"{p['n']}{'' if w >= 0.99 else ' (' + str(int(w * 100)) + '% to miss)'}" for p, w in sorted(outs, key=lambda o: -o[1] * mpg(o[0])))
        to = []
        for j in mates:
            if j["n"] not in gains: continue
            base = mpg(j)
            recent = (j.get("l10") or [None] * len(st))[mi] or base
            if recent < rule["min_recv_mpg"]: continue            # fringe players: a percentage of almost nothing
            proj = min(recent + gains[j["n"]], min(rule["cap_mpg"], max(base * rule["cap_mult"], base + rule["cap_add"])))
            pct = min((proj / recent - 1) * 100, rule["max_pct"])
            if pct >= rule["min_pct"]:
                to.append({"n": j["n"], "pct": round(pct, 1), "src": "vacancy",
                           "why": f"{len(outs)} rotation players out or doubtful ({names}) free up about {freed:.0f} new minutes; "
                                  f"he is projected at {proj:.0f} min vs {recent:.0f} over his last 10 games"})
        if to: out.setdefault(team, []).append({"kind": "depth", "n": "Team injuries", "s": "", "w": 1.0, "to": to})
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
        b = vacancy_boosts(nba, inj("nba"))
        sports["nba"] = b
        print(f"[ok]   boosts nba: {sum(len(e['to']) for v in b.values() for e in v)} teammate boosts on {len(b)} teams")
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
