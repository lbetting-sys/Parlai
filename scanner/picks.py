"""Daily picks log and grading.

Every refresh this script:
  1. Re-runs the website's Best edges ranking in Python (same math as index.html), keeps the top
     TOP_N props per sport, and saves them in docs/data/picks_log.json. Picks for games that have not
     started are replaced by the latest run, so the logged pick is the last one made before the game.
  2. Grades logged picks whose game has been played, using the game logs in {sport}_players.json.
  3. Writes docs/data/results.json for the Results tab.

Grading rule: a pick is a one-unit flat bet at the logged price. Win pays the profit on the price, loss
costs 1, a push returns the stake. If the player never appears in the game log for that game after
VOID_DAYS, the pick is marked void (books refund a player who does not play).
"""
import json, re, math, pathlib, datetime, unicodedata
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data"
TOP_N = 30
W, CV = 0.2, 0.3                      # the site's default "Medium" and "Typical"
WIN = {"nba": "l10", "nfl": "l5", "nhl": "l10"}     # default form windows, same as the site
MIN_G = {"nba": 10, "nfl": 6, "nhl": 10}
STATS = {"nba": ["pts", "reb", "ast", "tpm"], "nfl": ["pyd", "ryd", "cyd", "rec", "att", "cmp", "car"],
         "nhl": ["shots_on_goal", "points", "goals", "assists"]}
VOID_DAYS = {"nba": 3, "nfl": 8, "nhl": 3}
KEEP_DAYS = 90
ET = ZoneInfo("America/New_York")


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


# ---- the same math as index.html ----
def cdf(z):
    t = 1 / (1 + 0.2316419 * abs(z))
    d = 0.3989423 * math.exp(-z * z / 2)
    p = d * t * (0.3193815 + t * (-0.3565638 + t * (1.781478 + t * (-1.821256 + t * 1.330274))))
    return 1 - p if z > 0 else p

def prob(o): return -o / (-o + 100) if o < 0 else 100 / (o + 100)
def profit(o): return o / 100 if o > 0 else 100 / -o

def pois_over(ex, line):
    """Chance a Poisson count lands above the line (push chance removed on whole-number lines)."""
    k = math.floor(line)
    t = math.exp(-ex); s = t
    for i in range(1, k + 1):
        t *= ex / i; s += t
    p = 1 - s
    if line == k: p = p / (1 - t) if t < 1 else 0.0
    return p

def pe_math(avg, line, ov, un, ratio, w, cv, adj, count=False):
    ex = avg * min(1.25, max(0.75, 1 + w * (ratio - 1))) * (1 + adj)
    sd = cv * ex
    po = pois_over(ex, line) if count else 1 - cdf((line - ex) / sd)
    pu = 1 - po
    qo, qu = prob(ov), prob(un)
    fair = qo / (qo + qu)
    return {"pO": po, "pU": pu, "eO": po * profit(ov) - pu, "eU": pu * profit(un) - po,
            "dO": (po - fair) * 100, "dU": (pu - (1 - fair)) * 100}


def bx_for(boosts, sp, team, name):
    """Suggested injury boost (percent) for one player, same rule as the page."""
    pct, why = 0.0, []
    me = nkey(sp, name)
    for e in ((boosts or {}).get("sports", {}).get(sp, {}) or {}).get(team, []):
        if nkey(sp, e["n"]) == me: continue
        if e["kind"] == "star":
            if me in {nkey(sp, n) for n in e.get("except", [])}: continue
            pct += e["pct"]; why.append(f"{e['why']}: +{e['pct']}% for his teammates")
        else:
            for t in e["to"]:
                if nrm(t["n"]) == me:
                    pct += t["pct"]; why.append(f"{t['why']}: +{t['pct']}%")
    return min(round(pct, 1), 30.0), why


def dvp_rows(dvp, sp, pos):
    s = (dvp.get(sp) or {}).get(pos)
    if not s: return None
    return {a: float(b) for a, b in (x.split(":") for x in s.split(","))}


def embedded_dvp():
    """Fallback: the DvP tables hard-coded in index.html, used if dvp.json has none."""
    try:
        s = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    except Exception:
        return {}
    out = {}
    for sp, var in (("nfl", "NFL"), ("nba", "NBA")):
        m = re.search(r"var %s=\{(.*?)\nvar " % var, s, re.S)
        if m:
            out[sp] = {k: v for k, v in re.findall(r'(\b[A-Z]{1,2}):"([^"]*)"', m.group(1))}
    return out


def rank_props(sp, odds, players, dvp, boosts, use_boosts=True):
    """All scored props for one sport, best edge first. Mirrors pkBuild in index.html."""
    stats = players["stats"]
    idx = {}
    for p in players["players"]:
        k = nkey(sp, p["n"]) + "|" + p["t"]
        idx[k] = None if k in idx else p      # two players with the same key on one team: ambiguous, skip
    win, ming = WIN[sp], MIN_G[sp]
    cache, rows = {}, []
    for ev_id, player, stat, line, books in odds["props"]:
        ev = odds["events"].get(ev_id)
        if not ev or stat not in STATS[sp] or stat not in stats: continue
        si = stats.index(stat)
        p = idx.get(nkey(sp, player) + "|" + ev["a"]) or idx.get(nkey(sp, player) + "|" + ev["h"])
        if not p or not p.get("dp") or p["g"] < ming: continue
        drows = cache.get(p["dp"])
        if drows is None:
            drows = cache[p["dp"]] = dvp_rows(dvp, sp, p["dp"]) or {}
        opp = ev["h"] if p["t"] == ev["a"] else ev["a"]
        if opp not in drows: continue
        lg = sum(drows.values()) / len(drows)
        avg = (p.get(win) or [None] * len(stats))[si]
        if avg is None or not avg > 0: continue
        bpct, why = bx_for(boosts, sp, p["t"], p["n"]) if use_boosts else (0.0, [])
        best = None
        for book, (ov, un) in books.items():
            q = pe_math(avg, line, ov, un, drows[opp] / lg, W, CV, bpct / 100, sp == "nhl")
            over = q["dO"] >= q["dU"]
            d = q["dO"] if over else q["dU"]
            if best is None or d > best["d"]:
                best = {"d": d, "pm": q["pO"] if over else q["pU"], "side": "Over" if over else "Under",
                        "odds": ov if over else un, "book": book}
        rows.append({"id": f"{sp}|{ev_id}|{nrm(player)}|{stat}", "sp": sp, "name": p["n"], "team": p["t"], "opp": opp,
                     "st": stat, "line": line, "side": best["side"], "odds": best["odds"], "book": best["book"],
                     "pm": round(best["pm"], 4), "d": round(best["d"], 2), "avg": round(avg, 2),
                     "ssn": round(p["s"][si], 2) if p["s"][si] is not None else None,
                     "bx": bpct, "t": ev["t"], "ng": len(p.get("gl") or [])})
    rows.sort(key=lambda r: -r["d"])
    return rows


def parse_t(t):
    return datetime.datetime.fromisoformat(str(t).replace("Z", "+00:00"))


def update_log(log, sp, ranked, now):
    """Replace not-yet-started picks of this sport with the newest top list; frozen picks stay."""
    keep = [r for r in log if r["sp"] != sp or parse_t(r["t"]) <= now]
    have = {r["id"] for r in keep}
    new = [r for r in ranked if parse_t(r["t"]) > now][:TOP_N]
    return keep + [r for r in new if r["id"] not in have]


def grade(log, players_by_sp, now):
    for r in log:
        if r.get("res") in ("hit", "miss", "push", "void"): continue
        start = parse_t(r["t"])
        if start > now: continue
        pl = players_by_sp.get(r["sp"])
        if not pl: continue
        si = pl["stats"].index(r["st"])
        p = next((x for x in pl["players"] if x["n"] == r["name"] and x["t"] == r["team"]), None)
        if not p: continue
        new = [g for g in (p.get("gl") or [])[r["ng"]:] if g[1] == r["opp"]]
        if new:
            v = new[0][2][si]
            if v is None: continue
            r["act"] = v
            r["res"] = "push" if v == r["line"] else ("hit" if (v > r["line"]) == (r["side"] == "Over") else "miss")
        elif now - start > datetime.timedelta(days=VOID_DAYS[r["sp"]]):
            r["res"] = "void"
    return log


def units(r):
    if r.get("res") == "hit": return profit(r["odds"])
    if r.get("res") == "miss": return -1.0
    return 0.0


def tally(rs):
    g = [r for r in rs if r.get("res") in ("hit", "miss", "push")]
    h = sum(r["res"] == "hit" for r in g); m = sum(r["res"] == "miss" for r in g)
    return {"n": len(g), "hit": h, "miss": m, "push": len(g) - h - m,
            "units": round(sum(units(r) for r in g), 2),
            "rate": round(h / (h + m), 3) if h + m else None,
            "model": round(sum(r["pm"] for r in g if r["res"] != "push") / (h + m), 3) if h + m else None}


def day_of(r): return parse_t(r["t"]).astimezone(ET).strftime("%Y-%m-%d")


def build_results(log, now):
    graded = [r for r in log if r.get("res") in ("hit", "miss", "push")]
    days = sorted({day_of(r) for r in graded})
    last = days[-1] if days else None
    cutoff = (now.astimezone(ET) - datetime.timedelta(days=7)).strftime("%Y-%m-%d")
    bins = [(0.50, 0.55), (0.55, 0.60), (0.60, 0.65), (0.65, 0.70), (0.70, 1.01)]
    cal = []
    for lo, hi in bins:
        b = [r for r in graded if r["res"] != "push" and lo <= r["pm"] < hi]
        if b:
            cal.append({"lo": lo, "hi": min(hi, 1.0), "n": len(b), "model": round(sum(r["pm"] for r in b) / len(b), 3),
                        "rate": round(sum(r["res"] == "hit" for r in b) / len(b), 3)})
    by_day = [{"date": d, **tally([r for r in graded if day_of(r) == d])} for d in days[-14:]]
    keep = [r for r in log if (day_of(r) in days[-2:]) or r.get("res") is None]
    show = sorted(keep, key=lambda r: (day_of(r), -r["d"]))
    return {"updated": now.strftime("%Y-%m-%d %H:%M UTC"), "last_day": last,
            "yesterday": tally([r for r in graded if day_of(r) == last]) if last else None,
            "week": tally([r for r in graded if day_of(r) >= cutoff]), "all": tally(graded),
            "by_sport": {sp: tally([r for r in graded if r["sp"] == sp]) for sp in ("nba", "nfl", "nhl")},
            "by_day": by_day, "calibration": cal,
            "pending": sum(1 for r in log if not r.get("res")),
            "picks": [r for r in show if last and day_of(r) == last]}


def load(path):
    try: return json.loads(pathlib.Path(path).read_text())
    except Exception: return None


def run(now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    log = load(OUT / "picks_log.json") or []
    dvp = load(OUT / "dvp.json") or {}
    emb = embedded_dvp()
    for sp in ("nfl", "nba", "nhl"):
        if not dvp.get(sp): dvp[sp] = emb.get(sp, {})
    boosts = load(OUT / "boosts.json")
    players = {}
    for sp in ("nba", "nfl", "nhl"):
        pl, od = load(OUT / f"{sp}_players.json"), load(OUT / f"odds_{sp}.json")
        players[sp] = pl
        if not pl or not od:
            print(f"[skip] picks {sp}: missing {'players' if not pl else 'odds'} file"); continue
        ranked = rank_props(sp, od, pl, dvp, boosts)
        log = update_log(log, sp, ranked, now)
        print(f"[ok]   picks {sp}: {len(ranked)} scored, {sum(1 for r in log if r['sp'] == sp and parse_t(r['t']) > now)} upcoming logged")
    log = grade(log, players, now)
    oldest = (now - datetime.timedelta(days=KEEP_DAYS)).isoformat()
    log = [r for r in log if r["t"] >= oldest[:19]]
    res = build_results(log, now)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "picks_log.json").write_text(json.dumps(log, separators=(",", ":")))
    (OUT / "results.json").write_text(json.dumps(res, separators=(",", ":")))
    a = res["all"]
    print(f"[ok]   picks graded: {a['n']} total ({a['hit']}-{a['miss']}-{a['push']}), {res['pending']} pending")


if __name__ == "__main__":
    run()
