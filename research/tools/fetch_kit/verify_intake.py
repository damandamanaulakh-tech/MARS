#!/usr/bin/env python3
"""FAIL-CLOSED intake auditor. Nothing enters the register until this passes.

FIXED 2026-08-09 (session review of the uploaded kit):
- Actually fail-closed now: exits 1 when any hard gate breaks (the original
  only printed numbers and always exited 0 — "fail-closed" was a caption).
- coverage_note is computed (rows vs weekdays in the file's own date span),
  not an always-empty column.
- Non-monotonic dates are a hard failure alongside duplicates.
- Reads the .csv.gz files the fixed fetcher writes (and plain .csv).
- The promised Kite-vs-Upstox cross-check EXISTS now: matching symbols in
  data/ohlcv_kite/ are compared close-by-close on shared dates.

Hard gates (exit 1): OHLC invariant violations > 0 · duplicate dates > 0 ·
non-monotonic dates > 0 · a price that is missing, not a number, zero or
negative · negative or unreadable volume · an empty file · no file at all ·
cross-check mismatch (>0.5% on >1% of shared days, or no shared day).
Every row that fails is written to REJECTED_ROWS_<today>.csv with its reason
(row D25, 23 Dec 2026: the cross-check never reached the verdict, a blank cell
crashed the run, and zero, negative or missing prices passed).
Soft flags (reported, human judges): |daily return| > 20% days · coverage < 60%.
"""
import csv
import datetime as dt
import glob
import gzip
import hashlib
import math
import os
import sys


def _open(path):
    return gzip.open(path, "rt") if path.endswith(".gz") else open(path)


def sha16(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()[:16]


def weekdays_between(d0: str, d1: str) -> int:
    a, b = dt.date.fromisoformat(d0), dt.date.fromisoformat(d1)
    return sum(1 for i in range((b - a).days + 1)
               if (a + dt.timedelta(days=i)).weekday() < 5)


def number(text):
    """A finite number, else None (blank cell, text, NaN, infinity)."""
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def row_fault(r) -> str:
    """Why one row cannot be used; "" when it can."""
    p = [number(r.get(k)) for k in ("open", "high", "low", "close")]
    if any(x is None for x in p):
        return "price missing or not a number"
    if min(p) <= 0:
        return "price zero or negative"
    if r.get("volume") is not None and (number(r["volume"]) is None or number(r["volume"]) < 0):
        return "volume negative or not a number"
    o, h, l, c = p
    return "high or low does not hold the open and close" if h < max(o, c) - 1e-9 or l > min(o, c) + 1e-9 else ""


def audit_file(path, rejected=None):
    with _open(path) as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return dict(rows=0, note="EMPTY")
    dates = [r["date"] for r in rows]
    dup = len(dates) - len(set(dates))
    unsorted = sum(1 for a, b in zip(dates, dates[1:]) if b <= a)
    bad = big = 0
    prev = None
    for r in rows:
        why = row_fault(r)
        if why:
            bad += 1
            if rejected is not None:
                rejected.append([path, r.get("date", "")] + [r.get(k, "") for k in ("open", "high", "low", "close", "volume")] + [why])
            continue
        c = float(r["close"])
        if prev and prev > 0 and abs(c / prev - 1) > 0.20:
            big += 1
        prev = c
    span_days = weekdays_between(min(dates), max(dates))
    coverage = len(rows) / span_days if span_days else 0.0
    return dict(rows=len(rows), dmin=min(dates), dmax=max(dates), dup=dup,
                unsorted=unsorted, bad=bad, big=big,
                coverage=f"{coverage:.0%}", cov=coverage, note="")


def cross_check(upstox_dir, kite_dir):
    """Close-by-close comparison on shared dates. Returns report rows."""
    out = []
    for kp in sorted(glob.glob(f"{kite_dir}/*.csv")):
        sym = os.path.basename(kp)[:-4]
        up = None
        for ext in (".csv.gz", ".csv"):
            cand = f"{upstox_dir}/{sym}{ext}"
            if os.path.exists(cand):
                up = cand
                break
        if not up:
            continue
        with _open(up) as f:
            u = {r["date"]: number(r["close"]) or 0.0 for r in csv.DictReader(f)}
        with open(kp) as f:
            k = {r["date"]: number(r["close"]) or 0.0 for r in csv.DictReader(f)}
        shared = sorted(set(u) & set(k))
        if not shared:
            out.append([sym, 0, "", "NO SHARED DATES", True])
            continue
        # a close one side does not have is a difference, not a skipped day
        diffs = [abs(u[d] / k[d] - 1) if k[d] > 0 and u[d] > 0 else 1.0 for d in shared]
        n_bad = sum(1 for x in diffs if x > 0.005)
        out.append([sym, len(shared), f"{max(diffs):.4%}",
                    f"{n_bad} days >0.5%", n_bad > 0.01 * len(shared)])
    return out


def main():
    raw = os.getenv("FETCH_OUT", "data/ohlcv_upstox").rstrip("/")
    cleaned = sorted(glob.glob(f"{raw}_clean_*"))          # what clean_intake.py wrote, newest last
    upstox_dir = cleaned[-1] if cleaned else raw
    print(f"Reading {upstox_dir}")
    rejected = []
    rep = [["file", "rows", "date_min", "date_max", "dup_dates", "unsorted",
            "ohlc_invalid", "ret_gt20_days", "coverage", "sha256_16"]]
    hard_fail = 0
    files = sorted(glob.glob(f"{upstox_dir}/*.csv") +
                   glob.glob(f"{upstox_dir}/*.csv.gz"))
    files = [f for f in files
             if "_failures" not in f and "_rejected" not in f]
    low_cov = 0
    for p in files:
        a = audit_file(p, rejected)
        if a["rows"] == 0:
            rep.append([p, 0, "", "", 0, 0, 0, 0, "", sha16(p)])
            rejected.append([p, "", "", "", "", "", "", "empty file"])
            hard_fail += 1
            continue
        rep.append([p, a["rows"], a["dmin"], a["dmax"], a["dup"],
                    a["unsorted"], a["bad"], a["big"], a["coverage"],
                    sha16(p)])
        hard_fail += a["dup"] + a["unsorted"] + a["bad"]
        if a["cov"] < 0.60:
            low_cov += 1
    with open("DATA_INTAKE_REPORT.csv", "w", newline="") as f:
        csv.writer(f).writerows(rep)

    if not files:
        print("No price file found.")
        hard_fail += 1
    if rejected:
        with open(f"REJECTED_ROWS_{dt.date.today().isoformat()}.csv", "w", newline="") as f:
            csv.writer(f).writerows([["file", "date", "open", "high", "low", "close", "volume", "reason"]] + rejected)
        print(f"{len(rejected)} rejected row(s) -> REJECTED_ROWS_{dt.date.today().isoformat()}.csv")

    xrows = []
    if os.path.isdir("data/ohlcv_kite"):
        xrows = cross_check(upstox_dir, "data/ohlcv_kite")
        with open("CROSS_CHECK_REPORT.csv", "w", newline="") as f:
            csv.writer(f).writerows(
                [["symbol", "shared_days", "max_close_diff", "verdict", "fails"]] + xrows)
        hard_fail += sum(bool(x[4]) for x in xrows)

    n = len(rep) - 1
    tot_bad = sum(int(r[6]) for r in rep[1:])
    tot_big = sum(int(r[7]) for r in rep[1:])
    print(f"Audited {n} files | OHLC-invalid: {tot_bad} | dup/unsorted included "
          f"in hard gate | |ret|>20% days: {tot_big} (investigate) | "
          f"coverage<60%: {low_cov} files (often late listings — judge)")
    if xrows:
        print(f"Cross-check: {len(xrows)} symbols, {sum(bool(x[4]) for x in xrows)} disagree -> CROSS_CHECK_REPORT.csv")
    print("Report: DATA_INTAKE_REPORT.csv")
    if hard_fail:
        print(f"HARD GATE FAILED ({hard_fail} violations) — data must not "
              f"enter the register.")
        sys.exit(1)
    print("Hard gates PASSED.")


if __name__ == "__main__":
    main()
