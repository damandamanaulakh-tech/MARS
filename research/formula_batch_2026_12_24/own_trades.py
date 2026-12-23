"""PLAN.md on the owner's own closed trades: the Trades file of the Reports page.

Runs on Colab (the notebook carries this file) or anywhere with a network. Prices come from
Upstox's public daily candles, no login. Nothing is sent anywhere: the result is a zip to keep.
Entry rules are judged on what each trade really made; sale rules on a replay, against the live
sale rules replayed the same way.
"""
import gzip
import io
import json
import time
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import numpy as np
import pandas as pd

import formula_tests as F

NAMES = {
    "E01": "Momentum without the latest month", "E02": "Momentum by downside swings only", "E03": "Score crossed 62 in the last 5 sessions",
    "E04": "10 sessions in a row above the 200-day average", "E05": "Weekly and monthly trend up", "E06": "Yearly volatility 60% or less",
    "E07": "Nifty above its Supertrend", "E08": "Pocket pivot in the last 5 sessions", "E09": "100-day EMA above 300-day EMA",
    "E10": "12-day EMA above 26-day EMA", "E11": "MACD above its signal", "E12": "Daily range growing", "E13": "Heikin Ashi trend",
    "E14": "Pulled back 25% of its rise", "E15": "5-day average crossed the 50-day", "E16": "Not stretched above its 20-day average",
    "E17": "Share price Rs 50 or more", "E18": "Ticket 2% or less of daily trading", "E19": "Delivery 25% or more",
    "E20": "Up over 20 days and above the 50-day average", "E22": "Bought no more than 0.5% above the signal", "E23": "Not a twin of another buy that day",
    "E24": "Wait for +1% before buying", "X01": "Stop to cost after 1 ATR", "X01b": "Stop to cost after +5%", "X01c": "Stop to cost after +8%",
    "X02": "Chandelier trail", "X03": "Supertrend trail", "X04": "Sell half half-way to the target", "X05": "Sell in thirds",
    "X06": "Sell half at 2R, let the rest run", "X07": "Sell after 10 sessions without progress", "X07b": "Sell after 20 sessions without progress",
    "X08": "Stop judged on the day's close", "X09": "Stop away from obvious levels", "X10": "Let it run past the target", "X11": "Lock profit in steps",
    "X12": "Add to winners", "X13": "Add once when down", "X14": "Sell after 5 sessions", "X15": "Trail arms later (Short, Swing)",
    "X16": "Wider stop for jumpy stocks (Short, Swing, Positional)", "S01": "Same rupee risk on every trade", "S02": "Equal tickets",
}
RATIOS = [1 / 10, 1 / 5, 1 / 4, 1 / 3, 1 / 2, 2 / 3, 3 / 4, 4 / 5, 5 / 6, 10 / 11, 2, 5, 10]


# ------------------------------------------------------------------ the Trades file
def segment(r):
    """Which segment bought it, or '' when the file does not say (it has a segment column from the next app update)."""
    told = str(r.get("segment") or "").strip()
    why, tags = str(r.get("reasoning") or "").strip(), str(r.get("tags") or "")
    if told and told != "nan":
        return told
    if "ocean" in tags or why.upper().startswith("OCEAN"):
        return "ocean"
    if why.startswith(("MOM ", "NIFTY200_MOMENTUM")) or why.upper().startswith("OWNER BUY") or "owner_pick" in tags or "buy_desk" in tags:
        return "nifty200_momentum"
    if r["reason"] == "SQUARE_OFF" or r["entry_date"].date() == r["exit_date"].date():
        return "intraday"
    return ""


def load(path):
    t = pd.read_csv(path)
    need = {"ticker", "qty", "entry_date", "exit_date", "entry_price", "exit_price", "net_pnl", "reason"}
    if not need <= set(t.columns):
        raise SystemExit("This is not the app's Trades file: it lacks " + ", ".join(sorted(need - set(t.columns))))
    for k in ("entry_date", "exit_date"):
        t[k] = pd.to_datetime(t[k], format="ISO8601") + pd.Timedelta(hours=5, minutes=30)       # the app stores UTC
    said = {}
    for why, bad in (("restated for a split or bonus", t.reason == "CORPORATE_ACTION_RESTATED"), ("no price or quantity", ~(t.entry_price * t.qty > 0))):
        if bad.any():
            said[why] = int(bad.sum())
            t = t[~bad]
    t["segment"] = [segment(r) for r in t.to_dict("records")]
    t["ticket"] = t.entry_price * t.qty
    t["actual"] = t.net_pnl / t.ticket
    return t.reset_index(drop=True), said


# ------------------------------------------------------------------ prices
def _get(url, tries=5):
    for k in range(tries):
        try:
            q = urllib.request.Request(url, headers={"Accept": "*/*", "User-Agent": "python-research"})
            return urllib.request.urlopen(q, timeout=30).read()
        except Exception as e:                                       # noqa: BLE001
            if getattr(e, "code", 0) in (400, 404) or k == tries - 1:
                return None
            time.sleep(1.5 * (k + 1))


def keys():
    raw = _get("https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz")
    if raw is None:
        raise SystemExit("Upstox's stock list did not answer; run this cell again")
    rows = json.loads(gzip.decompress(raw))
    k = {r["trading_symbol"] + ".NS": r["instrument_key"] for r in rows if r.get("segment") == "NSE_EQ"}
    return {**k, "^NSEI": "NSE_INDEX|Nifty 50"}


def candles(key, first, last):
    raw = _get(f"https://api.upstox.com/v2/historical-candle/{urllib.parse.quote(key, safe='')}/day/{last}/{first}")
    c = (json.loads(raw).get("data") or {}).get("candles") if raw else None
    if not c:
        return None
    d = pd.DataFrame([x[:6] for x in c], columns=["day", "Open", "High", "Low", "Close", "Volume"])
    d.index = pd.to_datetime(d.pop("day").str[:10])
    return d.astype(float).sort_index()


def delivery(days, names):
    """20-session delivery needs NSE's daily files; a day that does not answer is left out."""
    want = {n[:-3] for n in names}

    def one(day):
        raw = _get(f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{day:%d%m%Y}.csv", tries=2)
        if not raw or not raw.lstrip().upper().startswith(b"SYMBOL"):
            return None
        d = pd.read_csv(io.BytesIO(raw), skipinitialspace=True)
        d.columns = [c.strip() for c in d.columns]
        d = d[d.SYMBOL.isin(want) & d.SERIES.isin(["EQ", "BE", "BZ"])]
        return pd.Series(pd.to_numeric(d.DELIV_PER, errors="coerce").to_numpy(), index=d.SYMBOL + ".NS", name=pd.Timestamp(day))
    with ThreadPoolExecutor(4) as ex:
        got = [s[~s.index.duplicated()] for s in ex.map(one, days) if s is not None]
    return pd.DataFrame(got).sort_index() if got else None


def on_basis(px, s, e):
    """The fill on the basis of the candles, which Upstox restates after a split; None when it fits no split."""
    fits = lambda p: .97 * s.l[e] <= p <= 1.03 * s.h[e]                  # noqa: E731
    if fits(px):
        return px
    near = px * min(RATIOS, key=lambda r: abs(s.c[e] / px / r - 1))
    return near if fits(near) else None


# ------------------------------------------------------------------ the run
def rupees(x):
    a = abs(x)
    return ("-" if x < 0 else "") + (f"Rs {a / 1e7:.2f} crore" if a >= 1e7 else f"Rs {a / 1e5:.2f} lakh" if a >= 1e5 else f"Rs {a:,.0f}")


def table(d, half, block, names, y0):
    rows = []
    for n in names:
        if n not in d or d[n].notna().sum() == 0:
            continue
        own = "base" if n == "E24" else y0
        two = F.judge(d, n, own, half, block, 1000)
        r = dict(rule=n, name=NAMES.get(n, n))
        if n[0] == "E":
            ref = d[d[n] == 0]
            r.update(trades=int(d[n].notna().sum()), left_out=len(ref), money_of_left_out=round((ref[own] * ref.ticket).sum()),
                     losers_avoided=int((ref[own] < 0).sum()), winners_given_up=int((ref[own] > 0).sum()))
            few = min(min(x["kept"], x["trades"] - x["kept"]) for x in two) < 15
        else:
            k = d[d[n].notna()] if n in d else d
            r.update(trades=len(k), money_change=round(((k[n] * k.get(n + "_put", pd.Series(1.0, index=k.index)).fillna(1) - k.base) * k.ticket).sum()) if n in d else None)
            few = len(k) < 60
        for x, tag in zip(two, ("older_half", "newer_half")):
            r[f"points_a_trade_{tag}"] = round(x.get("gain_pts", np.nan), 2)
            r[f"sure_{tag}"] = round(x.get("agree", np.nan), 2)
        r["answer"] = "too few trades" if few else F.verdict(two)
        rows.append(r)
    return pd.DataFrame(rows)


def scorecard(t):
    out = []
    for seg, g in [("all", t), *t.groupby(t.segment.replace("", "not told"))]:
        w, l = g[g.net_pnl > 0], g[g.net_pnl <= 0]
        eq = g.sort_values("exit_date").net_pnl.cumsum().to_numpy()
        fall = (eq - np.maximum.accumulate(np.r_[0, eq])[1:]).min() if len(eq) else 0
        rng, p = np.random.default_rng(7), g.net_pnl.to_numpy()
        lots = []
        for _ in range(10000 if len(g) >= 20 else 0):
            q = np.cumsum(rng.permutation(p))
            lots.append((q - np.maximum(np.maximum.accumulate(q), 0)).min())
        out.append(dict(segment=seg, trades=len(g), net=round(g.net_pnl.sum()), win_pct=round(100 * len(w) / len(g), 1), avg_win_pct=round(100 * w.actual.mean(), 2),
                        avg_loss_pct=round(100 * l.actual.mean(), 2), a_trade_pct=round(100 * g.actual.mean(), 2),
                        won_per_rupee_lost=round(w.net_pnl.sum() / -l.net_pnl.sum(), 2) if l.net_pnl.sum() < 0 else None, worst_fall=round(fall),
                        bad_luck_fall=round(np.percentile(lots, 5)) if lots else None))
    return pd.DataFrame(out)


def after_sale(stocks, t):
    rows = []
    for k in t.itertuples():
        s = stocks.get(k.ticker)
        if s is None:
            continue
        e = s.at(k.exit_date.date())
        px = on_basis(k.exit_price, s, e) if e >= 0 else None
        en = s.at(k.entry_date.date())
        buy = on_basis(k.entry_price, s, en) if en >= 0 else None
        if px is None or buy is None:
            continue
        rows.append(dict(reason=k.reason, **{f"after_{n}": (s.c[e + n] / px - 1) * 100 if e + n < len(s.c) else np.nan for n in (5, 10, 20)},
                         back_over_buy=float(s.c[e + 1:e + 21].max() > buy) if e + 20 < len(s.c) else np.nan))
    d = pd.DataFrame(rows)
    return d.groupby("reason").agg(trades=("after_5", "size"), after_5=("after_5", "mean"), after_10=("after_10", "mean"), after_20=("after_20", "mean"),
                                   back_over_buy_price_pct=("back_over_buy", lambda x: 100 * x.mean())).round(2).reset_index() if len(d) else d


def main(path, out="mars_result.zip", with_delivery=True, today=None):
    say = []

    def tell(*a):
        say.append(" ".join(str(x) for x in a))
        print(say[-1])
    t, dropped = load(path)
    tell(f"{len(t)} closed trades, bought {t.entry_date.min():%d %b %Y} to {t.entry_date.max():%d %b %Y}, net {rupees(t.net_pnl.sum())}.", f"Left out: {dropped}" if dropped else "")
    today, first = today or date.today(), (t.entry_date.min() - pd.Timedelta(days=1150)).date()
    k, names = keys(), sorted(t.ticker.unique())
    with ThreadPoolExecutor(5) as ex:
        got = dict(zip(names + ["^NSEI"], ex.map(lambda n: candles(k[n], first, today) if n in k else None, names + ["^NSEI"])))
    lost = [n for n in names if got[n] is None]
    if lost:
        tell(f"No prices for {len(lost)} stocks, left out:", ", ".join(lost))
    if got["^NSEI"] is None:
        raise SystemExit("Nifty's prices did not come; run this cell again")
    dl = None
    if with_delivery:
        lo, hi = t.entry_date.min().date() - timedelta(days=35), t.entry_date.max().date()
        dl = delivery([d.date() for d in got["^NSEI"].index if lo <= d.date() < hi], names)
        tell("Delivery days read from NSE:", 0 if dl is None else len(dl))
    stocks = {n: F.Stock(got[n], dl[n] if dl is not None and n in dl else None) for n in names if got[n] is not None}
    nifty = F.Stock(got["^NSEI"].assign(Volume=0.0))
    rows, odd = [], []
    for r in t.itertuples():
        s = stocks.get(r.ticker)
        e = s.at(r.entry_date.date()) if s else -1
        px = on_basis(r.entry_price, s, e) if e >= 0 and s.days[e] == np.datetime64(r.entry_date.date()) else None
        if px is None:
            odd.append(r.ticker)
            continue
        rows.append(dict(ticker=r.ticker, seg=r.segment if r.segment in F.SEG else "swing", day=pd.Timestamp(r.entry_date.date()), px=px, ticket=r.ticket,
                         actual=r.actual, told=r.segment))
    if odd:
        tell(f"{len(odd)} trades whose buy price or day does not fit the candles, left out:", ", ".join(sorted(set(odd))[:20]))
    q = pd.DataFrame(rows)
    d = F.run_trades(stocks, q, nifty, at_close=False)
    if len(d) < 40:
        raise SystemExit(f"Only {len(d)} trades can be read; at least 40 are needed")
    d["told"] = [x.told for x in q.itertuples() if x.ticker in stocks and stocks[x.ticker].at(x.day) - 1 >= 30]
    d["actual"] = d.actual.astype(float)
    half = np.where(d.day <= d.day.sort_values().iloc[(len(d) - 1) // 2], "first", "second")
    block = (d.day - pd.Timestamp("2000-01-03")).dt.days.to_numpy() // 7
    buys = table(d, half, block, [n for n in NAMES if n[0] == "E"], "actual")
    placed = d.told.isin(F.SEG).to_numpy() & (d.why != "open").to_numpy()
    p = d[placed].reset_index(drop=True)
    sales = table(p, half[placed], block[placed], [n for n in NAMES if n[0] in "XS" and n != "S02"], "base") if len(p) >= 40 else pd.DataFrame()
    tell(f"Buy rules read {len(d)} trades by what they really made. Sale rules replay the {len(p)} trades whose segment is known and which the replay has closed.")
    if len(p):
        tell(f"Check of the replay: it makes {100 * p.base.mean():.2f}% a trade where the app really made {100 * p.actual.mean():.2f}%.")
    path_ = d.groupby(d.told.replace("", "not told"))[[c for c in d if c[0] == "d" and c[1:].isdigit()]].mean().mul(100).round(2).reset_index()
    card, after = scorecard(t), after_sale(stocks, t)
    show = lambda x: x.to_string(index=False) if len(x) else "(nothing to show)"        # noqa: E731
    tell("\nHOW EACH SEGMENT DID (bad_luck_fall: the fall 1 in 20 orders of the same trades would beat)\n" + show(card))
    tell("\nBUY RULES: what each would have left out (money_of_left_out below 0 = money saved)\n" + show(buys))
    tell("\nSALE RULES: the same buys sold another way\n" + show(sales))
    tell("\nWHERE THE PRICE STOOD AFTER THE BUY, average % at day 1, 5, 10, 20, 40, 60\n" + show(path_))
    tell("\nWHAT THE STOCK DID AFTER THE SALE, average %\n" + show(after))
    tell("\nOne market of a few months: a rule that looks good here goes on only when the 12-year test agrees.")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n, x in (("buy_rules", buys), ("sale_rules", sales), ("segments", card), ("path_after_buy", path_), ("after_sale", after), ("trades_with_answers", d)):
            z.writestr(n + ".csv", x.to_csv(index=False))
        z.writestr("summary.txt", "\n".join(say))
    print("\nSaved", out)
    return d, buys, sales
