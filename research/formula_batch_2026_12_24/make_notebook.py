"""Puts the two programs into one Colab notebook. usage: python make_notebook.py <out.ipynb>"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOP = """# MARS: your closed trades against the new formulas

**Before you start:** in MARS open **Reports** and download **Trades** (`trades.csv`).

1. In the menu above choose **Runtime**, then **Run all**.
2. When the *Choose files* button appears below, pick `trades.csv`.
3. Wait two or three minutes. The tables appear, and `mars_result.zip` is saved to your computer.
4. Send that zip in the MARS chat.

Your file stays in this notebook. It only asks Upstox and NSE for public prices, and no login is needed. Nothing in MARS changes."""
RUN = """from google.colab import files
import own_trades

print("Pick the Trades file from MARS (trades.csv)")
chosen = files.upload()
own_trades.main(next(iter(chosen)))
files.download("mars_result.zip")"""


def cell(kind, text):
    c = dict(cell_type=kind, metadata={}, source=text.splitlines(keepends=True))
    return c if kind == "markdown" else {**c, "execution_count": None, "outputs": [], "metadata": {"cellView": "form"}}


def build():
    code = [cell("code", f"%%writefile {n}\n" + (HERE / n).read_text()) for n in ("formula_tests.py", "own_trades.py")]
    return dict(nbformat=4, nbformat_minor=0, metadata=dict(colab=dict(name="MARS closed trades test"), kernelspec=dict(name="python3", display_name="Python 3")),
                cells=[cell("markdown", TOP), *code, cell("code", "#@title Pick your Trades file and run\n" + RUN)])


if __name__ == "__main__":
    Path(sys.argv[1]).write_text(json.dumps(build(), indent=1))
