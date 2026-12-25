"""Build what the owner runs in Colab: mars_formula_pack.zip (the app's own formula code, the files it reads, the
formula web) and MARS_formula_web.ipynb.  usage: python3 pack.py <out dir> [files-read list ...]   (from the repo root: PYTHONPATH is not needed)

What goes in: every module of trading/ (no tests), the formula web, the earlier test program, and every data or
research file a run really read (the lists come from runs with FORMULA_WEB_FILES set); a folder read in part goes in whole."""
import json
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "src" if (HERE.parent / "src" / "trading").is_dir() else HERE.parents[1]      # a scratch copy of the app, else the repo this folder is in
WHOLE = ("data/shareholding/", "data/index_constituents/", "research/chityy_archive/trigger_layer_v0_2/")      # read stock by stock: all or nothing
ALWAYS = ("research/formula_batch_2026_12_24/formula_tests.py", "research/formula_batch_2026_12_24/own_trades.py",
          "research/formula_batch_2026_12_24/panel/verdict.json", "research/formula_batch_2026_12_24/panel/result.csv",
          "data/history_upstox_export_2026-07-19.zip", "data/upstox_nse_equities.csv")
NEVER = ("data/delivery_daily_2019_2026.csv.gz", "data/insider_pit.csv",       # 70 MB that end before the app's first trade (Aug 2026)
         "data/full_universe_2392.zip")                                         # 46 MB: its last days go in as a small copy (last_days)
WEB = ("web/__init__.py", "web/risk_sheet.py", "web/trade_report.py", "web/trade_performance.py")         # the two pages of the app whose readings the web shows
LAST_DAYS = ("data/full_universe_2392.zip", "data/full_universe_2392_last_days.zip", 10)


def members(read: set) -> list:
    want = set(ALWAYS)
    for f in read:
        if f.startswith(("data/", "research/")) and f not in NEVER:
            want.add(f)
    for p in (SRC / "data").iterdir():                    # every small table of the app: which stock needs which is not known beforehand
        if p.is_file() and p.suffix in (".csv", ".json") and p.stat().st_size < 1_000_000:
            want.add(f"data/{p.name}")
    for folder in WHOLE:
        if any(f.startswith(folder) for f in want):
            want |= {str(p.relative_to(SRC)) for p in (SRC / folder).rglob("*") if p.is_file()}
    code = [str(p.relative_to(SRC)) for p in (SRC / "trading").rglob("*.py") if "/tests/" not in str(p)] + list(WEB)
    return sorted(code) + sorted(want)


def last_days() -> bytes:
    """Every stock's last ten days of the app's July 2026 copy of all candles: enough to see whether today's candles
    were restated since (a split or bonus), at under 1 MB instead of 46."""
    import io
    src, _, keep = LAST_DAYS
    out = io.BytesIO()
    with zipfile.ZipFile(SRC / src) as z, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as o:
        for n in z.namelist():
            if n.endswith(".csv"):
                rows = z.read(n).decode().rstrip().splitlines()
                o.writestr(n, "\n".join([rows[0], *rows[1:][-keep:]]) + "\n")
    return out.getvalue()


def build(out: Path, lists: list) -> Path:
    read = set()
    for l in lists:
        read |= set(Path(l).read_text().split("\n"))
    out.mkdir(parents=True, exist_ok=True)
    z = out / "mars_formula_pack.zip"
    names = members(read)
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as f:
        for n in names:
            already = n.endswith((".zip", ".gz"))
            f.write(SRC / n, n, compress_type=zipfile.ZIP_STORED if already else zipfile.ZIP_DEFLATED)
        for p in sorted((HERE / "formula_web").glob("*")):
            if p.is_file() and not p.name.startswith("test_") and p.name != "dev.py":
                f.write(p, f"formula_web/{p.name}")
        f.writestr(LAST_DAYS[1], last_days())
        f.writestr("PACK.txt", "MARS formula web: the app's own formula code and files, for the Colab notebook MARS_formula_web.ipynb\n")
    (out / "pack_files.txt").write_text("\n".join(names))
    return z


CELL = r'''#@title MARS formula web: press the play button, then pick mars_formula_pack.zip and your Trades file { display-mode: "form" }
import os, subprocess, sys, zipfile
from google.colab import files
from IPython.display import HTML, display

HOME = os.environ.get("MARS_HOME", "/content")
PACK, PKGS, OUT = HOME + "/mars_pack", HOME + "/mars_pkgs", HOME + "/mars_out"
have = os.path.isfile(os.path.join(PACK, "formula_web", "main.py"))
print("Pick " + ("your Trades file (the pack is already here; pick it again only if you were sent a newer one)" if have
                 else "TWO files together: mars_formula_pack.zip AND your Trades file (from MARS > Reports)"))
got, trades = files.upload(), None
for name in got:
    path = os.path.join(HOME, name)
    if zipfile.is_zipfile(path) and "formula_web/main.py" in zipfile.ZipFile(path).namelist():
        subprocess.run(["rm", "-rf", PACK])                          # a newer pack replaces the old one whole
        zipfile.ZipFile(path).extractall(PACK)
    elif name.lower().endswith((".csv", ".json")):
        trades = path
if not os.path.isfile(os.path.join(PACK, "formula_web", "main.py")):
    raise SystemExit("mars_formula_pack.zip was not among the files. Run this cell again and pick it together with your Trades file.")
if not trades:
    raise SystemExit("Your Trades file was not among the files. In MARS open Reports, download Trades, then run this cell again and pick it.")

env = dict(os.environ, PYTHONPATH=PACK)
if not os.path.isdir(os.path.join(PKGS, "pandas")) and sys.version_info >= (3, 11):
    print("Getting the same pandas and numpy the app runs on (about 1 minute) ...")
    pip = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--target", PKGS, "pandas==PANDAS", "numpy==NUMPY"],
                         capture_output=True, text=True)
    if pip.returncode:
        print(pip.stderr[-600:])
        subprocess.run(["rm", "-rf", PKGS])
if os.path.isdir(os.path.join(PKGS, "pandas")):
    env["PYTHONPATH"] = PKGS + os.pathsep + PACK
else:
    print("Note: running on Colab's own pandas; a few numbers can differ slightly from the app's.")
run = subprocess.Popen([sys.executable, "-u", "-m", "formula_web.main", trades, "--out", OUT], env=env, cwd=PACK,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
for line in run.stdout:                                             # a cell shows only what Python itself prints
    print(line, end="")
if run.wait():
    raise SystemExit("The run stopped. Send the lines above to Claude.")
display(HTML(open(os.path.join(OUT, "formula_web.html")).read()))
files.download(os.path.join(OUT, "mars_formula_web_result.zip"))
'''
INTRO = """# MARS formula web

Every formula of MARS, and the rules of other apps MARS does not use, read for each of your closed trades as of the session before it was bought.

1. In MARS open **Reports** and download **trades with buy record.json** (the fuller file: each trade's segment, your own settings, and what MARS stored when it bought).
2. Press the play button of the cell below. When it asks, pick **two files together**: `mars_formula_pack.zip` and that file.
3. Wait about 5 minutes. The page opens below, and `mars_formula_web_result.zip` is saved to your computer: send that zip to Claude.

Nothing is sent anywhere except the request for public daily prices from Upstox and NSE. No login is asked for.

**The plain file works too.** With `trades.csv` (Reports > **Trades**, downloaded on or after 25 December 2026) the web knows each trade's segment, but it uses the
app's standard settings and what MARS stored at the buy stays empty. An older `trades.csv` names no segment: download it again.

To run it again in the same session (another Trades file, or after a new pack), press play again and pick the files you want to replace.
"""


def notebook(out: Path, pandas="3.0.5", numpy="2.4.6") -> Path:
    cell = CELL.replace("PANDAS", pandas).replace("NUMPY", numpy)
    nb = {"nbformat": 4, "nbformat_minor": 0, "metadata": {"colab": {"provenance": []}, "kernelspec": {"name": "python3", "display_name": "Python 3"}},
          "cells": [{"cell_type": "markdown", "metadata": {}, "source": INTRO.splitlines(keepends=True)},
                    {"cell_type": "code", "metadata": {"cellView": "form"}, "execution_count": None, "outputs": [], "source": cell.splitlines(keepends=True)}]}
    p = out / "MARS_formula_web.ipynb"
    p.write_text(json.dumps(nb, indent=1))
    return p


if __name__ == "__main__":
    o = Path(sys.argv[1])
    z = build(o, sys.argv[2:])
    print(z, round(z.stat().st_size / 1e6, 1), "MB", notebook(o))
