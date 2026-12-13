#!/usr/bin/env python3
"""Line Scanner refresher.
For every URL in sources.json: download the page, save EVERY table on it (all columns)
to docs/data/raw/<id>.json, and for defense-vs-position sources also build
docs/data/dvp.json for the website. If table parsing finds nothing and
ANTHROPIC_API_KEY is set, Claude reads the page text and extracts the numbers instead."""
import io, json, os, re, sys, pathlib, datetime
import pandas as pd, requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data"
UA = os.environ.get("SCANNER_UA", "LineScannerPersonal/1.0 (personal project)")
MODEL = "claude-sonnet-5-5"
HINTS = ["fd pts", "fpts", "fantasy points", "fantasy pts"]

CODES = {
 "nfl": dict(ARI="Cardinals",ATL="Falcons",BAL="Ravens",BUF="Bills",CAR="Panthers",CHI="Bears",CIN="Bengals",CLE="Browns",DAL="Cowboys",DEN="Broncos",DET="Lions",GB="Packers",HOU="Texans",IND="Colts",JAC="Jaguars",KC="Chiefs",LAC="Chargers",LAR="Rams",LV="Raiders",MIA="Dolphins",MIN="Vikings",NE="Patriots",NO="Saints",NYG="Giants",NYJ="Jets",PHI="Eagles",PIT="Steelers",SEA="Seahawks",SF="49ers",TB="Buccaneers",TEN="Titans",WAS="Commanders"),
 "nba": dict(ATL="Hawks",BKN="Nets",BOS="Celtics",CHA="Hornets",CHI="Bulls",CLE="Cavaliers",DAL="Mavericks",DEN="Nuggets",DET="Pistons",GSW="Warriors",HOU="Rockets",IND="Pacers",LAC="Clippers",LAL="Lakers",MEM="Grizzlies",MIA="Heat",MIL="Bucks",MIN="Timberwolves",NOR="Pelicans",NYK="Knicks",OKC="Thunder",ORL="Magic",PHI="76ers",PHO="Suns",POR="Trail Blazers",SAC="Kings",SAS="Spurs",TOR="Raptors",UTH="Jazz",WAS="Wizards"),
}
ALIAS = {"JAX":"JAC","WSH":"WAS","PHX":"PHO","UTA":"UTH","NOP":"NOR","BRK":"BKN"}

def team_code(cell, sport):
    text, codes = str(cell), CODES[sport]
    for tok in re.findall(r"[A-Za-z]+", text):
        u = ALIAS.get(tok.upper(), tok.upper())
        if u in codes: return u
    low = text.lower()
    for code, nick in codes.items():
        if re.search(r"\b" + re.escape(nick.lower()) + r"\b", low): return code
    return None

def colname(c): return " ".join(map(str, c)) if isinstance(c, tuple) else str(c)

def find_col(df, hints=HINTS):
    for h in hints:
        for c in df.columns:
            if h in colname(c).lower(): return c
    return None

def table_to_pairs(df, sport):
    vc = find_col(df)
    if vc is None: return None
    pairs = {}
    for _, row in df.iterrows():
        v = pd.to_numeric(row[vc], errors="coerce")
        if pd.isna(v): continue
        for c in df.columns:
            if c == vc: continue
            code = team_code(row[c], sport)
            if code: pairs[code] = float(v); break
    return sorted(pairs.items(), key=lambda kv: -kv[1]) if len(pairs) >= 28 else None

def get_html(url, render=False):
    if render:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch(); pg = b.new_page(user_agent=UA)
            pg.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font") else r.continue_())
            pg.goto(url, wait_until="domcontentloaded", timeout=60000)
            try: pg.wait_for_selector("table tr", timeout=30000)
            except Exception: print("       (no table appeared within 30s; reading the page as it is)")
            pg.wait_for_timeout(4000)
            html = pg.content(); b.close(); return html
    r = requests.get(url, headers={"User-Agent": UA}, timeout=30); r.raise_for_status(); return r.text

def promote_header(df):
    """Some pages have no real header cells, so pandas names columns 0,1,2... and the header text
    sits in one of the first rows. Find the row that contains a points label and use it as the header."""
    if find_col(df) is not None: return df
    for i in range(min(6, len(df))):
        cells = [str(x).strip() for x in df.iloc[i]]
        if any(h in c.lower() for h in HINTS for c in cells):
            seen, cols = {}, []
            for c in cells:
                n = c if c and c.lower() != "nan" else "col"
                k = seen.get(n, 0); seen[n] = k + 1
                cols.append(n if k == 0 else f"{n}_{k}")
            out = df.iloc[i + 1:].reset_index(drop=True).copy(); out.columns = cols
            return out
    return df

def read_tables(html):
    try: return [promote_header(t) for t in pd.read_html(io.StringIO(html))]
    except ValueError: return []

def llm_extract(html, sport, position):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key: return None
    text = re.sub(r"<(script|style).*?</\1>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text); text = re.sub(r"\s+", " ", text)[:60000]
    prompt = (f"Below is the text of a web page with {sport.upper()} defense-vs-{position} data. For every team, "
              "extract the fantasy points allowed per game to that position. Reply with ONLY a JSON object "
              "mapping team team name to number. Do not guess missing teams.\n\n" + text)
    r = requests.post("https://api.anthropic.com/v1/messages", timeout=120,
        headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json={"model": MODEL, "max_tokens": 4000, "messages": [{"role": "user", "content": prompt}]})
    r.raise_for_status()
    raw = "".join(b.get("text", "") for b in r.json()["content"]).strip()
    data = json.loads(re.sub(r"^```(json)?|```$", "", raw).strip())
    pairs = {}
    for name, v in data.items():
        code = team_code(name, sport)
        if code and isinstance(v, (int, float)): pairs[code] = float(v)
    return sorted(pairs.items(), key=lambda kv: -kv[1]) if len(pairs) >= 28 else None

def parse_team_blocks(tables, sport, d):
    """One long table where every team repeats in fixed blocks (e.g. ALL, PG, C, ...), each block
    holding `variants` rows (season, last 7, ...). Keeps variant `variant_index` of each block."""
    order, per, vi = d["block_order"], d["variants"], d.get("variant_index", 0)
    need, nteams = len(order) * per, len(CODES[sport])
    for t in tables:
        vc, rc, ac = find_col(t), find_col(t, ["reb"]), find_col(t, ["ast"])
        if vc is None or rc is None or ac is None: continue
        rows = []
        for _, row in t.iterrows():
            v, rb, a = (pd.to_numeric(row[c], errors="coerce") for c in (vc, rc, ac))
            if pd.isna(v): continue
            code = next((team_code(row[c], sport) for c in t.columns if c not in (vc, rc, ac) and team_code(row[c], sport)), None)
            if code: rows.append((code, float(v), float(rb), float(a)))
        if len(rows) != nteams * need: continue
        seen, out, reb, ast = {}, {g: {} for g in order}, {g: [] for g in order}, {g: [] for g in order}
        for code, v, rb, a in rows:
            k = seen.get(code, 0); seen[code] = k + 1
            if k >= need: break
            if k % per == vi:
                g = order[k // per]; out[g][code] = v; reb[g].append(rb); ast[g].append(a)
        if len(seen) != nteams or any(n != need for n in seen.values()): continue
        mean = lambda xs: sum(xs) / len(xs)
        pos = [g for g in d["positions"]]
        # sanity: guards should lead in assists, bigs in rebounds. If not, the block order is wrong.
        if "PG" in pos and "C" in pos:
            others = [g for g in pos if g != "PG"]
            if not all(mean(ast["PG"]) > mean(ast[g]) for g in others) or not all(mean(reb["C"]) > mean(reb[g]) for g in pos if g != "C"):
                print("       block-order sanity check failed (PG should lead assists, C rebounds)"); return None
        return {g: sorted(out[g].items(), key=lambda kv: -kv[1]) for g in pos if len(out[g]) == nteams}
    return None

def get_tab_tables(url, tabs):
    """Open the page in a browser, click each tab label in turn, and return the visible table's HTML for each."""
    from playwright.sync_api import sync_playwright
    out = {}
    with sync_playwright() as p:
        b = p.chromium.launch(); pg = b.new_page(user_agent=UA)
        pg.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font") else r.continue_())
        pg.goto(url, wait_until="domcontentloaded", timeout=60000)
        try: pg.wait_for_selector("table tr", timeout=30000)
        except Exception: print("       (no table appeared within 30s)")
        pg.wait_for_timeout(4000)
        for label in tabs:
            try:
                loc = pg.locator("a, button, li, span").filter(has_text=re.compile(rf"^\s*{re.escape(label)}\s*$"))
                clicked = False
                for i in range(loc.count()):
                    el = loc.nth(i)
                    if el.is_visible():
                        el.click(timeout=5000); clicked = True; break
                if not clicked: print(f"       tab {label}: no clickable tab found"); continue
                pg.wait_for_timeout(2500)
                out[label] = pg.locator("table:visible").first.evaluate("e => e.outerHTML")
            except Exception as e:
                print(f"       tab {label}: {str(e)[:120]}")
        b.close()
    return out

def col_mean(df, hints):
    c = find_col(df, hints)
    return None if c is None else pd.to_numeric(df[c], errors="coerce").mean()

def run_tabs(s, dvp, sid):
    d = s["dvp"]; sport, positions = d["sport"], d["positions"]
    htmls = get_tab_tables(s["url"], positions)
    res, reb, ast, raw = {}, {}, {}, []
    for pos, h in htmls.items():
        ts = read_tables(h)
        raw += [{"columns": [colname(c) for c in t.columns], "rows": t.astype(str).values.tolist(), "tab": pos} for t in ts]
        for t in ts:
            pairs = table_to_pairs(t, sport)
            if pairs: res[pos] = pairs; reb[pos] = col_mean(t, ["reb"]); ast[pos] = col_mean(t, ["ast"]); break
        print(f"       tab {pos}: {'read ' + str(len(res[pos])) + ' teams' if pos in res else 'no usable table'}")
    (OUT / "raw" / f"{sid}.json").write_text(json.dumps({"url": s["url"], "tables": raw}))
    if len(res) != len(positions):
        print(f"[WARN] {sid}: got {len(res)} of {len(positions)} position tables. Keeping old data."); return False
    if len({compact(v) for v in res.values()}) != len(res):
        print(f"[WARN] {sid}: two tabs returned identical tables, so the clicks did not switch positions. Keeping old data."); return False
    if None not in (reb.get("C"), ast.get("PG")):
        if not all(ast["PG"] > ast[q] for q in res if q != "PG") or not all(reb["C"] > reb[q] for q in res if q != "C"):
            print(f"[WARN] {sid}: sanity check failed (PG should lead assists, C rebounds). Keeping old data."); return False
    for pos, pairs in res.items(): dvp.setdefault(sport, {})[pos] = compact(pairs)
    print(f"[ok]   {sid}: read tabs {list(res)}"); return True

def compact(pairs): return ",".join(f"{c}:{v:.2f}" for c, v in pairs)

def run():
    cfg = json.loads((ROOT / "scanner" / "sources.json").read_text())
    (OUT / "raw").mkdir(parents=True, exist_ok=True)
    path = OUT / "dvp.json"
    dvp = json.loads(path.read_text()) if path.exists() else {"nfl": {}, "nba": {}}
    ok = 0
    for s in cfg["sources"]:
        sid = s["id"]
        if s.get("dvp", {}).get("layout") == "tabs":
            try:
                if run_tabs(s, dvp, sid): ok += 1
            except Exception as e: print(f"[FAIL] {sid}: {e}")
            continue
        try:
            html = get_html(s["url"], s.get("render", False)); tables = read_tables(html)
        except Exception as e:
            print(f"[FAIL] {sid}: {e}"); continue
        raw = [{"columns": [colname(c) for c in t.columns], "rows": t.astype(str).values.tolist()} for t in tables]
        (OUT / "raw" / f"{sid}.json").write_text(json.dumps({"url": s["url"], "tables": raw}))
        print(f"[ok]   {sid}: saved {len(tables)} tables")
        d = s.get("dvp")
        if not d: ok += 1; continue
        sport, positions = d["sport"], d["positions"]
        if d.get("layout") == "team_blocks":
            res = parse_team_blocks(tables, sport, d)
            if not res or len(res) != len(positions):
                print(f"[WARN] {sid}: could not read the repeated-block layout. Keeping old data."); continue
            for pos, pairs in res.items(): dvp.setdefault(sport, {})[pos] = compact(pairs)
            print(f"       {sid}: read positions {list(res)} from block layout"); ok += 1; continue
        for i, t in enumerate(tables):
            print(f"       table {i+1}: {t.shape[0]} rows x {t.shape[1]} cols, columns={[colname(c) for c in t.columns][:8]}")
        found = [p for p in (table_to_pairs(t, sport) for t in tables) if p]
        if len(positions) == 1 and len(found) > 1:
            print(f"       {sid}: {len(found)} matching tables, using the one with the most teams")
            found = [max(found, key=len)]
        if not found and len(positions) == 1:
            try:
                p = llm_extract(html, sport, positions[0]); found = [p] if p else []
                if found: print(f"       {sid}: used Claude fallback")
            except Exception as e: print(f"       {sid}: Claude fallback failed: {e}")
        if len(found) != len(positions):
            print(f"[WARN] {sid}: expected {len(positions)} position table(s), found {len(found)} with a points column and 28+ recognizable teams. Keeping old data."); continue
        for pos, pairs in zip(positions, found): dvp.setdefault(sport, {})[pos] = compact(pairs)
        ok += 1
    man = []
    for f in sorted((OUT / "raw").glob("*.json")):
        if f.name == "index.json": continue
        try:
            d = json.loads(f.read_text()); man.append({"id": f.stem, "url": d.get("url", ""), "tables": len(d.get("tables", []))})
        except Exception: pass
    (OUT / "raw" / "index.json").write_text(json.dumps({"sources": man}))
    dvp["updated"] = datetime.datetime.now(datetime.timezone.utc).strftime("%b %d, %Y %H:%M UTC")
    path.write_text(json.dumps(dvp, indent=1))
    if ok == 0: sys.exit("No source succeeded")

if __name__ == "__main__":
    run()
    try:
        import nhl; nhl.run()
    except Exception as e:
        print(f"[FAIL] nhl: {e}")
    try:
        import odds; odds.run()
    except Exception as e:
        print(f"[FAIL] odds: {e}")
    try:
        import externals; externals.run()
    except Exception as e:
        print(f"[FAIL] externals: {e}")
    try:
        import nhl_players; nhl_players.run()
    except Exception as e:
        print(f"[FAIL] nhl_players: {e}")
    try:
        import nfl_players; nfl_players.run()
    except Exception as e:
        print(f"[FAIL] nfl_players: {e}")
    try:
        import nba_players; nba_players.run()
    except Exception as e:
        print(f"[FAIL] nba_players: {e}")
    try:
        import boosts; boosts.run()
    except Exception as e:
        print(f"[FAIL] boosts: {e}")
    try:
        import picks; picks.run()
    except Exception as e:
        print(f"[FAIL] picks: {e}")

