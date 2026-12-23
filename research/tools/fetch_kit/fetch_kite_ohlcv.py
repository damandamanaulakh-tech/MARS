#!/usr/bin/env python3
"""CROSS-CHECK fetch: sample symbols via Kite Connect, compared against Upstox.

Requires the historical-data add-on on your Kite Connect app. Never the
primary source. The actual close-by-close comparison lives in
verify_intake.py (FIXED 2026-08-09 — the original kit claimed the compare
existed but never implemented it).

TOKENS (row S47, 23 Dec 2026). A token is a password for the day:

* The one-time LOGIN token (Kite calls it the request token) is read from a
  hidden prompt, or from the environment variable KITE_REQUEST_TOKEN. It is
  never taken as a word on the command line: other programs on the machine
  and the shell's history can read those.
* The ACCESS token Kite hands back is written straight to a private file
  (owner read/write only) and is never printed. The file is
  `.kite_access_token` in the folder you run from; set KITE_TOKEN_FILE to
  put it elsewhere. `--sample` reads KITE_ACCESS_TOKEN if it is set, else
  that file.

    python fetch_kite_ohlcv.py --auth          # asks for the login token, hidden
    python fetch_kite_ohlcv.py --sample 25
"""
import csv
import datetime as dt
import getpass
import os
import sys
import time

try:  # optional: a .env file is a convenience, not a requirement
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # pragma: no cover - depends on the machine
    pass

DEFAULT_TOKEN_FILE = ".kite_access_token"
REQUEST_TOKEN_ENV = "KITE_REQUEST_TOKEN"
ACCESS_TOKEN_ENV = "KITE_ACCESS_TOKEN"
TOKEN_FILE_ENV = "KITE_TOKEN_FILE"

_kite = None


def client():
    """The Kite client, built on first use so this file can be read, tested
    and asked for --help without the kiteconnect package or any key."""
    global _kite
    if _kite is None:
        from kiteconnect import KiteConnect
        _kite = KiteConnect(api_key=os.getenv("KITE_API_KEY", ""))
    return _kite


def token_file() -> str:
    return os.getenv(TOKEN_FILE_ENV) or DEFAULT_TOKEN_FILE


def read_request_token() -> str:
    """Environment first, else a prompt that does not echo. Never argv."""
    token = (os.getenv(REQUEST_TOKEN_ENV) or "").strip()
    if not token:
        token = getpass.getpass("Kite login (request) token, typing is hidden: ").strip()
    if not token:
        raise SystemExit("No login token given. Nothing was sent to Kite.")
    return token


def save_access_token(token: str, path: str | None = None) -> str:
    """Write the token to a file only its owner can read. The file is created
    private (never widened afterwards) and an older, looser file is tightened
    before the new token goes in."""
    path = path or token_file()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        if hasattr(os, "fchmod"):  # not on Windows, where the mode above is all there is
            os.fchmod(fd, 0o600)
        os.write(fd, (token + "\n").encode())
    finally:
        os.close(fd)
    return path


def load_access_token() -> str:
    token = (os.getenv(ACCESS_TOKEN_ENV) or "").strip()
    if token:
        return token
    try:
        with open(token_file(), encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def auth(request_token: str | None = None, kite=None) -> str:
    """Trade the login token for the day's access token and store it. Prints
    where it was stored, never the token itself."""
    kite = kite or client()
    session = kite.generate_session(request_token or read_request_token(),
                                    api_secret=os.getenv("KITE_API_SECRET"))
    path = save_access_token(session["access_token"])
    print(f"Access token saved to {path} (private file). It is not shown here.")
    return path


def run(sample_n=25, kite=None):
    token = load_access_token()
    if not token:
        raise SystemExit("No access token. Run:  python fetch_kite_ohlcv.py --auth")
    kite = kite or client()
    kite.set_access_token(token)
    ins = [i for i in kite.instruments("NSE")
           if i["instrument_type"] == "EQ" and i["segment"] == "NSE"]
    updir = os.getenv("FETCH_OUT", "data/ohlcv_upstox")
    ups = os.listdir(updir) if os.path.isdir(updir) else []
    have = {f.split(".")[0] for f in ups}          # .csv and .csv.gz alike
    picks = [i for i in ins if i["tradingsymbol"] in have][:sample_n]
    os.makedirs("data/ohlcv_kite", exist_ok=True)
    frm, to = dt.date(2015, 1, 1), dt.date.today()
    for i, inst in enumerate(picks, 1):
        rows, cur = [], frm
        while cur < to:                            # Kite day candles: <=2000d/req
            chunk_end = min(cur + dt.timedelta(days=1800), to)
            rows += kite.historical_data(inst["instrument_token"], cur,
                                         chunk_end, "day")
            cur = chunk_end + dt.timedelta(days=1)
            time.sleep(0.4)
        with open(f"data/ohlcv_kite/{inst['tradingsymbol']}.csv", "w",
                  newline="") as f:
            w = csv.writer(f)
            w.writerow(["symbol", "date", "open", "high", "low", "close",
                        "volume"])
            for r in rows:
                w.writerow([inst["tradingsymbol"], r["date"].date(), r["open"],
                            r["high"], r["low"], r["close"], r["volume"]])
        print(f"[{i}/{len(picks)}] {inst['tradingsymbol']}: {len(rows)} rows")
    print("Cross-check data written. Now run verify_intake.py — it compares "
          "these closes against the Upstox files on shared dates.")


def main(argv=None) -> int:
    argv = list(sys.argv if argv is None else argv)
    if "--auth" in argv[1:]:
        extra = [a for a in argv[1:] if a != "--auth"]
        if extra:
            # The old form was `--auth <token>`. Refuse it without repeating
            # what was typed: the point is that it should not have been there.
            print("Do not put the login token on the command line: other programs "
                  "and the shell history can read it. Run `--auth` alone and paste "
                  f"the token at the hidden prompt, or set {REQUEST_TOKEN_ENV}. "
                  "Nothing was sent to Kite.", file=sys.stderr)
            return 2
        auth()
        return 0
    run(int(argv[argv.index("--sample") + 1]) if "--sample" in argv else 25)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
