"""Run the notebook's own cell outside Colab: stand-ins for google.colab.files and IPython.display, a temporary
home folder. usage: python3 try_notebook.py <notebook> <pack zip> <trades file> [home dir]"""
import json
import os
import shutil
import sys
import tempfile
import types

nb, pack, trades = sys.argv[1:4]
home = sys.argv[4] if len(sys.argv) > 4 else tempfile.mkdtemp(prefix="mars_home_")
os.environ["MARS_HOME"] = home
picked = [p for p in (pack, trades) if p != "-"]


def upload():
    for p in picked:
        shutil.copy(p, os.path.join(home, os.path.basename(p)))
    return {os.path.basename(p): b"" for p in picked}


shown = {}
files = types.SimpleNamespace(upload=upload, download=lambda p: shown.setdefault("download", p))
colab = types.ModuleType("google.colab"); colab.files = files
google = types.ModuleType("google"); google.colab = colab
display = types.ModuleType("IPython.display"); display.HTML = lambda s: s; display.display = lambda s: shown.setdefault("page", len(s))
ipython = types.ModuleType("IPython"); ipython.display = display
sys.modules.update({"google": google, "google.colab": colab, "IPython": ipython, "IPython.display": display})
cell = "".join(next(c for c in json.load(open(nb))["cells"] if c["cell_type"] == "code")["source"])
exec(compile(cell, "notebook cell", "exec"), {"__name__": "__main__"})
print("NOTEBOOK CELL OK", shown, "home:", home)
