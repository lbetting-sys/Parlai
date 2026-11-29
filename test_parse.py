import sys, io, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scanner"))
import pandas as pd, scan

def table(rows, col):
    h = "".join(f"<tr><td>{t}</td><td>{v}</td></tr>" for t, v in rows)
    return pd.read_html(io.StringIO(f"<table><tr><th>Team</th><th>{col}</th></tr>{h}</table>"))[0]

def test_team_code():
    assert scan.team_code("MIA Miami Heat", "nba") == "MIA"
    assert scan.team_code("Jacksonville Jaguars", "nfl") == "JAC"
    assert scan.team_code("JAX", "nfl") == "JAC"
    assert scan.team_code("PHX", "nba") == "PHO"

def test_pairs_sorted_and_threshold():
    codes = list(scan.CODES["nfl"])
    t = table([(c, 10 + i) for i, c in enumerate(codes)], "FPTS")
    p = scan.table_to_pairs(t, "nfl")
    assert p[0][0] == codes[-1] and len(p) == 32
    assert scan.table_to_pairs(table([("DAL", 5)], "FPTS"), "nfl") is None

def test_no_value_column():
    assert scan.table_to_pairs(table([("DAL", 5)], "Attempts"), "nfl") is None
