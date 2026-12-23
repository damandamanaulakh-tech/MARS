"""Fetches NSE's evening file of all futures and options, one a day, and keeps each stock's option levels.
usage: python fetch.py <folder>   (about 640 files of 1 to 2 MB; 20 minutes; a day already in the folder is skipped)"""
import csv
import io
import json
import sys
import time
import zipfile
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from trading import option_levels as O                              # noqa: E402
from trading.nse_daily import FO_URL, OPTION_COLUMNS, _get, _num    # noqa: E402


def levels(raw, day):
    by = {}
    z = zipfile.ZipFile(io.BytesIO(raw))
    with z.open(z.namelist()[0]) as fh:
        for r in csv.DictReader(io.TextIOWrapper(fh, encoding="latin-1")):
            if r["FinInstrmTp"] == "STO":
                if r["TradDt"] != day.isoformat():
                    return {}
                x, kind, *rest = (r[k] for k in OPTION_COLUMNS)
                by.setdefault(r["TckrSymb"], []).append((date.fromisoformat(x), kind, *(_num(v) or 0.0 for v in rest)))
    return {s: x for s, rows in by.items() if (x := O.one_stock(rows, day))}


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    day = date(2026, 12, 22)
    while day >= date(2024, 7, 8):
        f = out / f"{day}.json"
        if day.weekday() < 5 and not f.exists():
            raw = _get(FO_URL.format(day))
            f.write_text(json.dumps(levels(raw, day) if raw else {}))
            time.sleep(.25)
        day -= timedelta(days=1)
