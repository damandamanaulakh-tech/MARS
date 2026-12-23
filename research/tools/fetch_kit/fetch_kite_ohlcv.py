#!/usr/bin/env python3
"""CROSS-CHECK fetch: sample symbols via Kite Connect, compared against Upstox.

Requires the historical-data add-on on your Kite Connect app. Never the
primary source. The actual close-by-close comparison lives in
verify_intake.py (FIXED 2026-08-09 — the original kit claimed the compare
existed but never implemented it).

TOKENS (row S47, 23 Dec 2026). A token is a password for the day:

* The one-time LOGIN token (Kite calls it the request token) is asked for at
  a hidden prompt. A program that starts this one may pass it in the
  environment variable KITE_REQUEST_TOKEN instead. It is never taken as a word
  on the command line: other programs and the shell's history can read those.
* The ACCESS token Kite hands back is written straight to a file and is never
  printed: `.kite_access_token` in the folder you run from, or the path in
  KITE_TOKEN_FILE. The fetch uses that file; KITE_ACCESS_TOKEN is used only
  when there is no such file.

    python fetch_kite_ohlcv.py --auth                # log in: asks, hidden
    python fetch_kite_ohlcv.py --sample 25           # fetch
    python fetch_kite_ohlcv.py --auth --sample 25    # log in, then fetch
"""
import argparse
import csv
import datetime as dt
import getpass
import os
import sys
import time
import warnings

DEFAULT_TOKEN_FILE = ".kite_access_token"
REQUEST_TOKEN_ENV = "KITE_REQUEST_TOKEN"
ACCESS_TOKEN_ENV = "KITE_ACCESS_TOKEN"
TOKEN_FILE_ENV = "KITE_TOKEN_FILE"

_kite = None


def load_env():
    """Read a .env file, if the machine has one and python-dotenv. Called when
    the script is RUN, never when it is imported: importing must not change
    another program's environment."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv()


def client():
    """The Kite client, built on first use: loading this file needs neither
    the kiteconnect package nor a key."""
    global _kite
    if _kite is None:
        from kiteconnect import KiteConnect
        _kite = KiteConnect(api_key=os.getenv("KITE_API_KEY", ""))
    return _kite


def token_file() -> str:
    return os.path.expanduser(os.getenv(TOKEN_FILE_ENV) or DEFAULT_TOKEN_FILE)


def read_request_token() -> str:
    """The login token from the environment, else a prompt that does not echo.
    Where the typing cannot be hidden it stops instead of showing it."""
    token = (os.getenv(REQUEST_TOKEN_ENV) or "").strip()
    if token:
        print(f"Using the login token in {REQUEST_TOKEN_ENV}. It works once: "
              "remove it before the next login.")
        return token
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            token = getpass.getpass("Kite login (request) token, typing is hidden: ").strip()
        except getpass.GetPassWarning:
            raise SystemExit("This window cannot hide what you type. Run the script in a normal "
                             "terminal. Nothing was sent to Kite.") from None
    if not token:
        raise SystemExit("No login token given. Nothing was sent to Kite.")
    return token


def open_token_file(path: str) -> int:
    """Open (create) the token file for writing, readable by its owner only,
    without emptying it. Done BEFORE the login token is spent: that token
    works once, so a path that cannot be written must stop the login first."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
    except OSError as exc:
        raise SystemExit(f"The token file {path} cannot be written ({exc.strerror}). Set {TOKEN_FILE_ENV} "
                         "to a file you can write. Nothing was sent to Kite.") from None
    try:
        if hasattr(os, "fchmod"):      # not on Windows
            os.fchmod(fd, 0o600)
    except OSError as exc:
        os.close(fd)
        raise SystemExit(f"The token file {path} cannot be made private ({exc.strerror}). Set {TOKEN_FILE_ENV} "
                         "to a file of your own. Nothing was sent to Kite.") from None
    return fd


def load_access_token() -> str:
    """The file --auth wrote, else KITE_ACCESS_TOKEN. The file first: an old
    token left in .env must not beat the one just logged in for."""
    path = token_file()
    try:
        with open(path, encoding="utf-8") as fh:
            token = fh.read().strip()
    except FileNotFoundError:
        token = ""
    except OSError as exc:
        raise SystemExit(f"The token file {path} cannot be read ({exc.strerror}).") from None
    given = (os.getenv(ACCESS_TOKEN_ENV) or "").strip()
    if token and given and given != token:
        saved = dt.datetime.fromtimestamp(os.path.getmtime(path))
        print(f"Using the token saved in {path} on {saved:%d %b at %H:%M}; {ACCESS_TOKEN_ENV} holds a "
              "different one. To use that one, delete the file.")
    return token or given


def auth(kite=None) -> str:
    """Trade the login token for the day's access token and store it. Says
    where it was stored, never the token itself."""
    path = token_file()
    fd = open_token_file(path)
    try:
        request_token = read_request_token()
        kite = kite or client()
        session = kite.generate_session(request_token, api_secret=os.getenv("KITE_API_SECRET"))
        os.ftruncate(fd, 0)
        os.write(fd, (session["access_token"] + "\n").encode())
    finally:
        os.close(fd)
    print(f"Access token saved to {path}. It is not shown here."
          + ("" if os.name == "posix" else " On this system the file is as private as its folder:"
             " keep it where only you can read."))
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


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        """argparse repeats the word it could not place. That word may be a
        token, so say what is accepted instead and repeat nothing."""
        print("Not understood. Accepted: --auth, --sample <number>, --help. Never type a token here: "
              "other programs and the shell's history can read the command line. Run --auth alone and "
              "paste it at the hidden prompt. Nothing was sent to Kite.", file=sys.stderr)
        raise SystemExit(2)


def main(argv=None) -> int:
    ap = _Parser(allow_abbrev=False, description="Fetch a sample of symbols from Kite to cross-check Upstox.")
    ap.add_argument("--auth", action="store_true", help="log in: asks for the login token, hidden")
    ap.add_argument("--sample", type=int, metavar="N", help="how many symbols to fetch (25 if not given)")
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    load_env()
    if args.auth:
        auth()
        if args.sample is None:
            return 0
    run(25 if args.sample is None else args.sample)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
