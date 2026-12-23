#!/usr/bin/env python3
"""Surgical intake cleaner: the formal repair step between fetch and verify.

Two defect classes, both measured on the 2026-08-09 full-universe fetch:
1. Duplicate dates. Identical rows (an API chunk-boundary echo, 1 row in ~45% of
   symbols) lose the copy. Rows that DIFFER: the one whose close is nearest the
   last kept close BEFORE that day stays; without an earlier day none does.
2. Rows that cannot be true (a price missing, zero or negative, a high or low that
   does not hold the open and close, negative volume). Never repaired.

Row D26, 23 Dec 2026. Three things stay apart:
  <folder>                    the raw files, never written to
  <folder>_clean_<today>/     the cleaned copies; verify_intake.py reads the newest
  <folder>_rejected.csv       every row left out, with the day of the run; added to,
                              never replaced
Before, the raw file was overwritten, a second run wiped the list of rejections, and
a conflict was settled by the NEXT day's price, which nobody knew on the day.
"""
import csv
import datetime as dt
import glob
import gzip
import os
import shutil

from verify_intake import number, row_fault

HEAD = ["run", "file", "date", "open", "high", "low", "close", "volume", "reason"]


def _open(path, mode="rt"):
    return gzip.open(path, mode, newline="") if path.endswith(".gz") else open(path, mode.rstrip("t") or "r", newline="")


def _near(a, b, tol=0.002):
    """OHLC within tol and equal volume: a boundary echo, not a conflict."""
    try:
        return a.get("volume") == b.get("volume") and all(abs(float(a[k]) / float(b[k]) - 1) <= tol for k in ("open", "high", "low", "close"))
    except (ValueError, ZeroDivisionError):
        return False


def clean_rows(rows):
    """(rows to keep, [(row, reason)] left out, echoes dropped, conflicting days)."""
    by_date, keep, out = {}, [], []
    for r in rows:
        by_date.setdefault(r["date"], []).append(r)
    echoes = conflicts = 0
    for day in sorted(by_date):
        group = by_date[day]
        usable = [r for r in group if not row_fault(r)]
        out += [(r, row_fault(r)) for r in group if row_fault(r)]
        if not usable:
            continue
        best = usable[0]
        if all(g == best or _near(g, best) for g in usable[1:]):
            echoes += len(usable) - 1
        else:
            conflicts += 1
            before = number(keep[-1]["close"]) if keep else None
            if before is None:
                out += [(g, "conflicting rows, no earlier day to judge by") for g in usable]
                continue
            best = min(usable, key=lambda g: abs(float(g["close"]) - before))
            out += [(g, "conflicting rows, further from the day before") for g in usable if g is not best]
        keep.append(best)
    return keep, out, echoes, conflicts


def main(today=None):
    src = os.getenv("FETCH_OUT", "data/ohlcv_upstox").rstrip("/")
    today = today or dt.date.today().isoformat()
    dst, log = f"{src}_clean_{today}", f"{src}_rejected.csv"
    files = [f for f in sorted(glob.glob(f"{src}/*.csv") + glob.glob(f"{src}/*.csv.gz"))
             if "_failures" not in f and "_rejected" not in f]
    if os.path.isdir(dst):
        shutil.rmtree(dst)                                   # this script's own output of the same day
    os.makedirs(dst)
    seen = set()
    if os.path.exists(log):
        with open(log, newline="") as f:
            seen = {tuple(r[1:]) for r in csv.reader(f)}
    fresh, echoes, conflicts, left_out = [], 0, 0, 0
    for path in files:
        with _open(path) as f:
            reader = csv.DictReader(f)
            rows, header = list(reader), reader.fieldnames
        kept, out, e, c = clean_rows(rows)
        echoes, conflicts, left_out = echoes + e, conflicts + c, left_out + len(out)
        with _open(os.path.join(dst, os.path.basename(path)), "wt") as f:
            w = csv.DictWriter(f, fieldnames=header or ["date"])
            w.writeheader()
            w.writerows(kept)
        for r, why in out:
            line = (os.path.basename(path), *(str(r.get(k, "")) for k in HEAD[2:-1]), why)
            if line not in seen:                             # a second look at the same raw file adds nothing twice
                seen.add(line)
                fresh.append((today, *line))
    new = not os.path.exists(log)
    with open(log, "a", newline="") as f:
        w = csv.writer(f)
        w.writerows(([HEAD] if new else []) + fresh)
    print(f"read {len(files)} files from {src} (unchanged) -> {dst} | echoes dropped: {echoes} | conflicting days: {conflicts} | "
          f"rows left out: {left_out}, {len(fresh)} of them new in {log}")


if __name__ == "__main__":
    main()
