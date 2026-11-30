#!/usr/bin/env python3
"""NHL data: shots-on-goal allowed by position (ShotProps) and ESPN team skating + goaltending tables.
Adds docs/data/dvp.json["nhl"] (C, LW, RW, D) and saves every table to docs/data/raw/ for the Stat explorer."""
import io, json, re, pathlib, datetime
import pandas as pd, requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "data"
UA = "LineScannerPersonal/1.0 (personal project)"
SHOT_URL = "https://shotpropz.com/nhl/sog-against-by-position/"
ESPN_URL = "https://www.espn.com/nhl/stats/team"
POSITIONS = ["C", "LW", "RW", "D"]

NICK = {"ANA": "Ducks", "BOS": "Bruins", "BUF": "Sabres", "CGY": "Flames", "CAR": "Hurricanes", "CHI": "Blackhawks",
        "COL": "Avalanche", "CBJ": "Blue Jackets", "DAL": "Stars", "DET": "Red Wings", "EDM": "Oilers", "FLA": "Panthers",
        "LAK": "Kings", "MIN": "Wild", "MTL": "Canadiens", "NSH": "Predators", "NJD": "Devils", "NYI": "Islanders",
        "NYR": "Rangers", "OTT": "Senators", "PHI": "Flyers", "PIT": "Penguins", "SJS": "Sharks", "SEA": "Kraken",
        "STL": "Blues", "TBL": "Lightning", "TOR": "Maple Leafs", "UTA": "Mammoth", "VAN": "Canucks",
        "VGK": "Golden Knights", "WSH": "Capitals", "WPG": "Jets"}
ALIAS = {"SJ": "SJS", "LA": "LAK", "TB": "TBL", "NJ": "NJD", "VEG": "VGK", "WAS": "WSH", "CAL": "CGY", "MON": "MTL",
         "NAS": "NSH", "UTAH": "UTA", "ARI": "UTA", "LV": "VGK", "CLB": "CBJ", "WIN": "WPG"}

def nhl_code(cell):
    s = str(cell)
    for code, nick in NICK.items():
        if re.search(rf"(?<![A-Za-z]){re.escape(nick)}", s): return code
    if re.search(r"(?<![A-Za-z])Utah", s): return "UTA"
    for tok in re.findall(r"(?<![A-Za-z])[A-Z]{2,4}(?![a-z])", s):
        tok = ALIAS.get(tok, tok)
        if tok in NICK: return tok
    return None

def colname(c): return " ".join(map(str, c)) if isinstance(c, tuple) else str(c)

def promote_header(df):
    names = [colname(c) for c in df.columns]
    if all(n.isdigit() for n in names) and len(df):
        df = df.copy(); df.columns = [str(x) for x in df.iloc[0]]; df = df.iloc[1:].reset_index(drop=True)
    return df

def read_tables(html):
    try: return [promote_header(t) for t in pd.read_html(io.StringIO(html))]
    except ValueError: return []

def page_html(url, render, clicks=()):
    """Return a list of HTML snapshots: the page as loaded, then after each click label."""
    if not render:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=30); r.raise_for_status(); return [r.text]
    from playwright.sync_api import sync_playwright
    out = []
    with sync_playwright() as p:
        b = p.chromium.launch(); pg = b.new_page(user_agent=UA)
        pg.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font") else r.continue_())
        pg.goto(url, wait_until="domcontentloaded", timeout=60000)
        try: pg.wait_for_selector("table tr td", timeout=30000)
        except Exception: print("       (no table appeared within 30s)")
        pg.wait_for_timeout(4000); out.append(pg.content())
        for label in clicks:
            try:
                loc = pg.locator("a, button, li, span").filter(has_text=re.compile(rf"^\s*{re.escape(label)}\s*$"))
                for i in range(loc.count()):
                    if loc.nth(i).is_visible():
                        loc.nth(i).click(timeout=5000); break
                else:
                    print(f"       tab {label}: no clickable tab found"); out.append(""); continue
                pg.wait_for_timeout(3000); out.append(pg.content())
            except Exception as e:
                print(f"       tab {label}: {str(e)[:100]}"); out.append("")
        b.close()
    return out

def save_raw(sid, url, tables):
    raw = [{"columns": [colname(c) for c in t.columns], "rows": t.astype(str).values.tolist()} for t in tables]
    (OUT / "raw").mkdir(parents=True, exist_ok=True)
    (OUT / "raw" / f"{sid}.json").write_text(json.dumps({"url": url, "tables": raw}))

# ---------- ShotProps: shots on goal against, by position ----------
def parse_sog(tables):
    """Return {pos: [(team, value), ...]} from tables that have a SA/GP column, in page order C, LW, RW, D."""
    found = []
    for t in tables:
        cols = {colname(c).strip().lower(): c for c in t.columns}
        vc = next((cols[k] for k in cols if k.replace(" ", "") in ("sa/gp", "sog/gp")), None)
        tc = next((cols[k] for k in cols if k == "team"), None)
        if vc is None or tc is None: continue
        pairs = {}
        for team, v in zip(t[tc], pd.to_numeric(t[vc], errors="coerce")):
            code = nhl_code(team)
            if code and pd.notna(v) and code not in pairs: pairs[code] = float(v)
        if len(pairs) >= 30: found.append(sorted(pairs.items(), key=lambda kv: -kv[1]))
    return found

def run_shotprops():
    sid = "nhl_shotprops"
    html = ""
    for render in (False, True):
        try: html = page_html(SHOT_URL, render)[0]
        except Exception as e:
            print(f"       {sid}: {'browser' if render else 'plain'} fetch failed: {str(e)[:100]}"); continue
        tables = read_tables(html); found = parse_sog(tables)
        if len(found) >= 4: break
    else:
        print(f"[WARN] {sid}: found {len(found) if html else 0} usable position tables, need 4. Keeping old data."); return None
    save_raw(sid, SHOT_URL, tables)
    found = found[:4]
    print(f"[ok]   {sid}: read {len(tables)} tables, positions {POSITIONS} with {[len(f) for f in found]} teams")
    return {pos: ",".join(f"{c}:{v:.2f}" for c, v in pairs) for pos, pairs in zip(POSITIONS, found)}

# ---------- ESPN: names table + stats table side by side ----------
def join_espn(tables, marker):
    """Find the stats table that has a column named like `marker`, and the names table with the same row count."""
    for st in tables:
        names = [colname(c).strip().lower() for c in st.columns]
        if not any(marker in n for n in names): continue
        for nt in tables:
            if nt is st or len(nt) != len(st): continue
            tcol = next((c for c in nt.columns if colname(c).strip().lower() == "team"), None)
            if tcol is None: continue
            codes = [nhl_code(x) for x in nt[tcol]]
            if sum(c is not None for c in codes) < 30: continue
            df = st.reset_index(drop=True).copy(); df.insert(0, "Team", codes)
            return df
    return None

def run_espn():
    ok = False
    try: snaps = page_html(ESPN_URL, True, clicks=["Goaltending"])
    except Exception as e: print(f"[FAIL] nhl_espn: {str(e)[:150]}"); return
    for sid, html, marker in (("nhl_espn_skating", snaps[0], "gf/g"),
                              ("nhl_espn_goaltending", snaps[1] if len(snaps) > 1 else "", "sv%")):
        df = join_espn(read_tables(html), marker) if html else None
        if df is None:
            print(f"[WARN] {sid}: could not pair the team-name table with the stats table. Keeping old data."); continue
        save_raw(sid, ESPN_URL, [df]); ok = True
        print(f"[ok]   {sid}: {len(df)} teams, columns {[colname(c) for c in df.columns][:10]}")
    return ok

def rebuild_manifest():
    man = []
    for f in sorted((OUT / "raw").glob("*.json")):
        if f.name == "index.json": continue
        try:
            d = json.loads(f.read_text()); man.append({"id": f.stem, "url": d.get("url", ""), "tables": len(d.get("tables", []))})
        except Exception: pass
    (OUT / "raw" / "index.json").write_text(json.dumps({"sources": man}))

def run():
    path = OUT / "dvp.json"
    dvp = json.loads(path.read_text()) if path.exists() else {}
    try:
        res = run_shotprops()
        if res: dvp["nhl"] = res; path.write_text(json.dumps(dvp, indent=1))
    except Exception as e: print(f"[FAIL] nhl_shotprops: {e}")
    try: run_espn()
    except Exception as e: print(f"[FAIL] nhl_espn: {e}")
    rebuild_manifest()

if __name__ == "__main__": run()
