"""Stages "Triggers", "Danger alarms" and "Other readings": the owner's 112 rise and fall patterns with their counts,
scores, gates and ladder stage; the 12 danger alarms; and what MARS only shows (growth lens, price shape, risk sheet,
flags, the stock against Nifty, the register's price items). Each is read on the bars before the buy day with the
app's own functions. What needs data nobody kept (news, option chains, that day's earnings dates) stays blank."""
from __future__ import annotations

import csv
from collections import Counter

import pandas as pd

from . import core
from .core import F, num

core.boot()                                                 # before the app is imported: no Yahoo, no news feed
from trading import danger, decision_evidence as de, external_panels as ep, flags, lens_v2, market_context as mc  # noqa: E402
from trading import register_v4 as rv, scoring, stock_profile as sp, triggers as T                                # noqa: E402
from trading.selection_sequence import STAGE_META, stage_for                                                      # noqa: E402
from trading.signals.futures_oi import comparable                                                                 # noqa: E402

NAME = "triggers"
MOM = scoring.MOMENTUM_MODE
EQUITY = 5e7                    # the lens and the risk sheet ask for the book's value, which no Trades file holds: Rs 5 crore
                                # is passed, and no reading kept here depends on it (shares of the book, not rupees)
TAIL = ep._PANEL_TAIL           # 420 bars: what the trigger pass and the lens page load
LONG = 2600                     # bars the register page loads
WIRED = "today's rule: since 4 Aug 2026"
PANEL = "approx: the stocks with prices stand in for the app's panel (today's rule: since 13 Aug 2026)"
POOL = "approx: the stocks with prices stand in for that day's scan list"
FILES = "inside the app's files only: "
# how exact a trigger's answer is, where it is not a plain price trigger (WIRED) or one fed by the price panel (PANEL)
HOW = {**dict.fromkeys(T.NEWS_FED, "blank offline: MARS keeps no archive of old headlines"),
       **dict.fromkeys(T.CHAIN_FED, "blank offline: no past option chains are kept"),
       **dict.fromkeys(("T12W_0098", "T12W_0105"), "blank offline: only today's earnings dates and analyst figures are kept; an earlier day would read the future"),
       **dict.fromkeys(("T12W_0100", "T12W_0101"), FILES + "the futures file ends in August 2026, and later days are only in MARS's database"),
       **dict.fromkeys(("T12W_0111", "T12W_0112"), FILES + "the deal files end in August 2026; in a month NSE cut at 70 rows, no row is no answer"),
       "T12W_0060": "approx: NSE's delivery files of this run start 40 days before the first buy (MARS looks back 120 sessions); blank under 30 days of them",
       "T12W_0095": "today's rule: since 13 Aug 2026"}                # Nifty and the stock's own bars: no panel
MOVE = {"RISE": ("a rise of 10% in 20 sessions", "yes"), "FALL": ("a fall of 10% in 20 sessions", "no"),
        "COLLAPSE": ("a fall of 20% in 20 sessions", "no"), "REVERSAL_UP": ("a dip and a turn up", "yes")}
VERDICT = {"VERIFIED": "held up", "SUPPORTED": "some support", "REJECTED": "no better than chance", "NOT_ENOUGH_EVIDENCE": "too few firings to judge"}
# the eight families of triggers: (id, plain words, what MARS's gates and ladder do with the count)
FAMILY = {T.F_COMPRESSION: ("compression", "a base before a move", "2 or more for the watch gate"),
          T.F_ACCUMULATION: ("accumulation", "quiet buying", "2 or more for the watch gate"),
          T.F_RECLAIM: ("reclaim", "a failed breakdown bought back", "1 = ladder stage Reclaim; 2 or more for the reversal gate"),
          T.F_RS: ("strength", "strength against its sector", ""), T.F_LIQUIDITY: ("volume", "a change in volume", ""),
          T.F_DISTRIBUTION: ("distribution", "selling into strength", "none for the watch gate; 3 or more is the avoid mark"),
          T.F_COLLAPSE: ("collapse", "collapse alarms", "any one sets the ladder warning"), T.F_EVENT: ("event", "news and large deals", "")}
SCORE = {"RISE": ("rise", "Rise score", "high"), "FALL": ("fall", "Fall warning score", "low"),
         "COLLAPSE": ("collapse", "Collapse score", "low"), "REVERSAL_UP": ("reversal", "Turn-up score", "high")}
GATE = {"GATE_RISE_WATCH_01": ("yes", "2 or more base triggers and 2 or more quiet-buying triggers, no selling trigger"),
        "GATE_RISE_ENTRY_01": ("yes", "rise score 65 or more, fall score under 35, and 80% of the price triggers readable"),
        "GATE_REVERSAL_01": ("yes", "2 or more reclaim triggers, with a panic or a sweep of support bought back"),
        "GATE_FALL_AVOID_01": ("no", "3 or more selling triggers, or a fall score of 55 or more"),
        "GATE_EXIT_WARN_01": ("no", "a breakout that failed within 5 sessions, or heavy volume with no progress"),
        "GATE_COLLAPSE_BLOCK_01": ("no", "collapse score 60 or more, or support broken on a volume spike"),
        "GATE_SECTOR_CONFIRM_01": ("", "MARS has no formula for it yet: always blank"),
        "GATE_EVENT_OVERLAY_01": ("", "MARS has no formula for it yet: always blank")}
ACTION = {"NONE": "nothing", "TIGHTEN": "tighten the stop", "EXIT_HALF": "sell half"}
HELD = "a what-if at the buy: MARS reads the alarms on holdings (before a buy only for Ocean)"
OCEAN = "all (Ocean: any alarm refuses the buy)"
COUNT = ("approx: one of the 12, the sector alarm, is read on the stocks with prices; blank when this run's prices could not read an alarm (the action "
         "is kept when two others fire); for a stock with no other stock of its sector in MARS's list the sector alarm is left out, as in MARS; ")
UNREAD = "; a trigger that could not be read is not counted, so a 'no' or a lower stage says only that the readable ones did not fire"
# what a danger alarm was tested against, by the test's labels and the alarm's side (scripts/bt_calibration_v1.py; danger.py names the stricter run)
FELL = {("strict", "FALL"): "a fall of 15% in 20 sessions", ("main", "FALL"): "a fall of 10% in 20 sessions", ("main", "COLLAPSE"): "a fall of 20% in 20 sessions",
        ("strict", "COLLAPSE"): "a fall deeper than 20% in 20 sessions (the stricter test's collapse mark; its files do not name the size)"}
SHORT = ("approx: the register page reads 2,600 sessions (about 10 years); blank when this run holds fewer for the stock and its prices start "
         "where the run's prices start (a stock listed later is read whole)")
PEERS = "approx: the stocks with prices stand in for the sector's stored prices; live, MARS reads this alarm only when NSE's lists confirm every stock of the sector"
YEAR = "2026 only: the app holds a checked list of sessions for 2026 alone, so it is blank when the 22 sessions are not all in that year"
LENS = ("approx: read with the Momentum score of the session before the buy; the page reads the score of the last scan, whichever segment's it was. "
        "The book is taken as Rs 5 crore (no Trades file holds its value); the reading is a share of the book and does not move with it")
# what MARS only shows: (id, name, answer, MARS's own mark, better side, the app's function, how exact)
OTHER = (("L.edge", "Lens: estimated edge a year (%)", "number", "0 at the Momentum floor (62 as the app ships); an estimate, not a measurement", "high",
          "lens_v2.v2_view", LENS),
         ("L.vol", "Lens: yearly volatility (%)", "number", "from the last 63 sessions", "low", "lens_v2.v2_view", "exact"),
         ("L.kelly", "Lens: Kelly share of the book (%)", "number", "0.29 of full Kelly, at most 5% (as the app ships)", "high", "lens_v2.v2_view", LENS),
         ("L.payoff", "Lens: payoff R (room to the year's high against a 5% stop)", "number", "", "high", "lens_v2.v2_view", "exact"),
         ("L.breakeven", "Lens: win rate needed to break even (%)", "number", "100 / (1 + payoff R)", "low", "lens_v2.v2_view", "exact"),
         ("L.impact", "Lens: price impact of this ticket (hundredths of a percent)", "number", "a square-root estimate from daily bars", "low",
          "lens_v2.impact_bps", "exact"),
         ("L.trap", "Lens: trap flag (two or more signs of a made-up move)", "yesno", "the lens would leave the stock out", "no", "lens_v2.is_trap", "exact"),
         ("S.shape", "Price shape of the last 120 sessions", "label", "uptrend / downtrend / range / turning", "", "stock_profile.shape", "exact"),
         ("K.atr", "Risk sheet: ATR as % of price", "number", "", "low", "risk_sheet.reading", "exact"),
         ("K.gap", "Risk sheet: largest overnight fall in two years (%)", "number", "a fall of 30% or more is read as a split and left out", "high",
          "risk_sheet.reading", "exact"),
         ("K.of_day", "Risk sheet: this ticket against a usual day's trading (%)", "number", "marked when over 2%", "low", "risk_sheet.line",
          "exact (the sheet also asks for the book's value: Rs 5 crore is passed and does not enter this number)"),
         ("G.cascade", "Flag: fell 5% or more on the last session", "yesno", "", "no", "flags.compute_flags", "exact"),
         ("G.sector_rout", "Flag: its sector stands 40% or more under its year's highs", "yesno", "the average of 3 or more stocks of the sector", "",
          "flags.compute_flags", POOL),
         ("G.f1", "Flag: three rising monthly lows (the turn test)", "yesno", "MARS shows it for holdings", "yes", "flags.compute_flags", "exact"),
         ("C.stock", "Stock's change over 21 sessions (%)", "number", "", "high", "market_context.compare", YEAR),
         ("C.nifty", "Nifty's change over the same 21 sessions (%)", "number", "", "", "market_context.compare", YEAR),
         ("C.vs_nifty", "Stock against Nifty over 21 sessions (points)", "number", "", "high", "market_context.compare", YEAR),
         ("C.vs_sector", "Stock against its sector index over 21 sessions (points)", "number", "", "high", "market_context.compare",
          "blank offline: needs the NSE sector index and the membership list MARS stored on that day"))
# the register's items that need only prices, or prices and Nifty: (id, kind, better side, what the number is)
REGISTER = (("B-03", "number", "", "price change over 20 sessions, %"),
            ("B-07", "number", "high", "6-month return minus Nifty's, in points"),
            ("E-01", "yesno", "no", "a long upper wick on heavy volume, closing low in the day's range"),
            ("E-02", "yesno", "yes", "heavy volume, a small body, and the low held"),
            ("E-03", "yesno", "no", "a close under the 20-day low on heavy volume"),
            ("E-04", "yesno", "no", "it broke the 20-day high and closed back under it"),
            ("E-05", "yesno", "yes", "ahead of Nifty over 3 months, above its 20-day average, within 5% of its high"),
            ("E-06", "yesno", "no", "a small bounce on thin volume inside a downtrend"),
            ("H-11", "number", "high", "growth of the price a year over 3 years, %"),
            ("H-12", "number", "high", "deepest fall from a peak in 3 years, %"),
            ("H-14", "yesno", "yes", "close above its 100-day average"),
            ("H-15", "number", "high", "12-month return minus Nifty's, in points"),
            ("H-16", "number", "low", "share, from 0 to 1, of the last 60 sessions that opened with a gap wider than one ATR"),
            ("H-17", "number", "low", "share, from 0 to 1, of the breakouts of the last 90 sessions that failed"),
            ("H-18", "number", "", "how often price turned near today's level in a year (recent turns count more)"),
            ("H-21", "number", "", "2-year return against its own history (above 2 a boom, under -2 a bust); needs 10 years of prices"),
            ("H-22", "number", "high", "average monthly return, %, of the calendar month the last session falls in, over every year of the prices read "
                                       "(the unfinished month of the buy counts as one); needs 6 years of prices"),
            ("W-001", "number", "high", "6-month return minus Nifty's, in points"),
            ("W-002", "yesno", "yes", "up over 6 months and ahead of Nifty"),
            ("W-003", "number", "high", "6-month return now minus the 6-month return three months ago, in points"),
            ("W-004", "number", "high", "6-month return left after Nifty's part is taken out, in points"),
            ("W-005", "number", "low", "yearly volatility left after Nifty's part is taken out, %"),
            ("W-006", "number", "low", "yearly volatility of the falling days, %"),
            ("W-009", "number", "", "last session's volume against its 20-day average (1 = usual)"),
            ("W-010", "number", "low", "price move per share traded over 60 sessions (higher = harder to trade)"),
            ("W-012", "number", "high", "money flow over 20 sessions, from -1 (sold into) to +1 (bought up)"),
            ("X-01", "number", "high", "12-month return leaving out the last month, %"),
            ("X-02", "number", "high", "yearly return above what its link to Nifty explains, % (safe rate assumed 6.5%)"),
            ("X-04", "number", "low", "yearly volatility, %"),
            ("X-09", "number", "high", "% above its 52-week low (the register wants 30 or more)"),
            ("X-10", "number", "high", "sessions in a row its 200-day average has risen (the register wants 20 or more)"),
            ("X-18", "yesno", "", "close outside a band of 3 ATR around the middle price of the day before (a simplified Supertrend)"),
            ("X-20", "number", "", "how far it moves with Nifty (beta; the register prefers 0.6 to 1.0)"))

PLAIN = {"B-03": "price change over 20 sessions", "B-07": "6-month return against Nifty", "E-01": "rejected at the high", "E-02": "selling absorbed",
         "E-03": "breakdown", "E-04": "false breakout", "E-05": "leader still leading", "E-06": "weak bounce in a downtrend",
         "H-11": "yearly growth of the price over 3 years", "H-12": "deepest fall in 3 years", "H-14": "above its 100-day average",
         "H-15": "12-month return against Nifty", "H-16": "how often it opens with a gap", "H-17": "failed breakouts",
         "H-18": "strength of the price level it stands at", "H-21": "boom or bust against its own history", "H-22": "how this calendar month usually goes",
         "W-001": "6-month return against Nifty (second reading)", "W-002": "rising and ahead of Nifty", "W-003": "6-month return speeding up or slowing",
         "W-004": "6-month return without Nifty's part", "W-005": "volatility without Nifty's part", "W-006": "volatility of the falling days",
         "W-009": "volume against its usual", "W-010": "how hard it is to trade", "W-012": "money flow over 20 sessions",
         "X-01": "12-month return without the last month", "X-02": "yearly return above what Nifty explains", "X-04": "yearly volatility",
         "X-09": "distance above its 52-week low", "X-10": "sessions its 200-day average has risen", "X-18": "outside a band of 3 ATR",
         "X-20": "how far it moves with Nifty"}
NIFTY_FED = ("B-07", "E-05", "H-15", "W-001", "W-002", "W-004", "W-005", "X-02", "X-20")      # the register's items that read Nifty beside the stock


def _spans() -> dict:
    """{trigger: "July 2024 to June 2026"} for the triggers whose data let the long test cover only a part of the 12 years."""
    try:
        rows = list(csv.DictReader(open(core.root() / "research" / "bt_calibration_external" / "run_2026-08-13" / "external_trigger_calibration.csv")))
    except OSError:
        return {}
    usual = Counter((r["first_eval"], r["last_eval"]) for r in rows).most_common(1)[0][0]
    return {r["trigger_id"]: f"{pd.Timestamp(r['first_eval']):%B %Y} to {pd.Timestamp(r['last_eval']):%B %Y}" for r in rows
            if (r["first_eval"], r["last_eval"]) != usual}


def _tested(c: dict | None, side: str, span: str = "") -> str:
    """One trigger's 12-year verdict in plain words."""
    if not c:
        return ""
    word, fires = VERDICT.get(c["proof_tag"], c["proof_tag"]), f"{c['fires']:,} firings"
    over = f"{span} only (as far as its data goes), those of the 191 stocks that have it" if span else "12 years, 191 stocks"
    if c.get("lift") is None or c["proof_tag"] == "NOT_ENOUGH_EVIDENCE":
        return f"{over}: {word} ({fires})"
    word = "worse than chance" if c["proof_tag"] == "REJECTED" and c["lift"] < 0.9 else word
    return f"{over}: {word}; {MOVE[side][0]} followed {c['lift']:.2f} times as often as on any day ({fires})"


def _alarm_tested(v: dict) -> str:
    """One danger alarm's verdict: which test, the size of fall it was judged on, and when that fall began."""
    strict, lead = v["labels"].startswith("strict"), v["lead"]
    fell = FELL.get(("strict" if strict else "main", v["side"]), "the fall")
    return (f"12 years, 191 stocks, the {'stricter' if strict else 'main'} test: held up; {fell}, beginning within 10 sessions of the alarm, came "
            f"{v['lift']:.2f} times as often as on any day" + (f"; at the median that 20-session fall began {lead:g} session{'s' * (lead != 1)} after the alarm" if lead else ""))


def _score_tested() -> dict:
    """{side: what the later half of the 12 years said of a score of 50 or more}."""
    try:
        rows = list(csv.DictReader(open(core.root() / "research" / "bt06" / "run_2026-08-24" / "score_calibration.csv")))
    except OSError:
        return {}
    return {r["side"]: f"2020 to 2026, 191 stocks: after a score of 50 or more, {MOVE[r['side']][0]} followed {float(r['lift']):.2f} times as often as on any day "
                       f"({int(r['windows_selected']):,} cases)" for r in rows if r["formula"] == "measured" and r["threshold"] == "50" and r["lift"]}


def _formulas() -> list:
    def f(id, name, stage, kind, rule="", good="", record="", source="", exact="exact", where="all", role="shown only"):
        return F(id, name, stage, kind, role, where, rule, good, record, source, exact)

    spans = _spans()
    out = [f("T." + t.id, t.name, "Triggers", "yesno", t.definition, MOVE[t.side][1], _tested(T.CALIBRATION.get(t.id), t.side, spans.get(t.id, "")),
             "triggers.stock_view",
             HOW.get(t.id, WIRED if t.ohlcv_ready else PANEL)) for t in T.TRIGGERS]
    for fam, (key, words, mark) in FAMILY.items():
        own = [t for t in T.TRIGGERS if t.family == fam]
        sides = {MOVE[t.side][1] for t in own}                # a family of rise triggers is better high, of fall triggers better low
        out.append(f("T.count." + key, f"Triggers fired: {words} (of {len(own)})", "Triggers", "number", mark,
                     "" if len(sides) > 1 else "high" if "yes" in sides else "low", "", "triggers.family_counts",
                     WIRED if all(t.ohlcv_ready for t in own) else PANEL + "; a trigger that could not be read is not counted"))
    said = _score_tested()
    out += [f("T.score." + key, name + " (0 to 100)", "Triggers", "number", "share of that side's readable price triggers that fired, each weighed by its 12-year record",
              good, said.get(side, ""), "triggers.side_scores", "today's rule: since 24 Aug 2026") for side, (key, name, good) in SCORE.items()]
    out.append(f("T.quality", "Price triggers that could be read (%)", "Triggers", "number", "80 or more for the entry gate", "high", "",
                 "triggers.data_quality_score", WIRED))
    for gid, name, _ in T.GATE_ROWS:
        good, rule = GATE[gid]
        out.append(f("T." + gid, name, "Triggers", "yesno", rule, good,
                     "2020 to 2026, 191 stocks: 8 entries, 25% won, -1.49% a trade" if gid == "GATE_RISE_ENTRY_01" else "", "triggers.evaluate_gates",
                     "blank: MARS has no formula for it" if not good else PANEL if gid == "GATE_REVERSAL_01" else WIRED))
    ladder = "selection_sequence.stage_for"
    out += [f("T.stage", "Ladder stage", "Triggers", "label", "Entry window = the watch gate passes; else Reclaim (1 trigger), Accumulating (2), Compressing (2), Quiet",
              "", "", ladder, PANEL + UNREAD),
            f("T.stage_warn", "Ladder warning", "Triggers", "yesno", "3 or more selling triggers, or any collapse alarm", "no", "", ladder, PANEL + UNREAD)]
    for tid, v in danger.VERIFIED.items():
        out.append(f("D." + tid, "Danger alarm: " + v["name"], "Danger alarms", "yesno", "once held: one alarm tightens the stop, two or more sell half", "no",
                     _alarm_tested(v), "danger.evaluate_stock",
                     (PEERS if tid == "T12W_0094" else HOW.get(tid, "today's rule: since 11 Aug 2026")) + "; " + HELD, OCEAN, "sells"))
    out += [f("D.count", "Danger alarms firing", "Danger alarms", "number", "0 = none; 1 tightens the stop of a holding; 2 or more sell half of it", "low", "",
              "danger.evaluate_stock", COUNT + HELD, OCEAN, "sells"),
            f("D.action", "What the danger rule would do to a holding", "Danger alarms", "label", "nothing / tighten the stop / sell half", "", "",
              "danger.plan", COUNT + HELD, OCEAN, "sells")]
    out += [f(id, name, "Other readings", kind, rule, good, "", source, exact) for id, name, kind, rule, good, source, exact in OTHER]
    for rid, kind, good, what in REGISTER:
        name = PLAIN.get(rid) or rv.REGISTRY_BY_ID[rid]["Parameter"].split(" [")[0].replace("_", " ")
        out.append(f("R." + rid, f"Register {rid}: {name}", "Other readings", kind, what, good, "", "register_v4.stock_view",
                     SHORT if rid in ("H-21", "H-22") else "exact"))
    return out


FORMULAS = _formulas()
_KIND = {f.id: f.kind for f in FORMULAS}


def prepare(ctx: core.Ctx) -> dict:
    """What every buy shares: the futures and deal files, and one day's price panel at a time."""
    deals, got = ep._load_deals(), ctx.extra.get("delivery")
    st = {"fo": ep._load_fo_oi(), "deals": deals, "day": None, "panel": None,
          # the first and the last day the deal files speak for (each stock's rows are in date order)
          "deal_days": (min(g["date"].iloc[0] for g in deals.values()), max(g["date"].iloc[-1] for g in deals.values())) if deals else None,
          # NSE's delivery % of this run, shaped as the app's own file is read: {symbol: delivered / traded by day}, 30 days or more
          "delivery": {} if got is None else {c.split(".")[0].upper(): s for c in got.columns if len(s := got[c].dropna() / 100) >= 30}}
    st["bare"] = _files(st, ep.PanelSet(sources=()))        # serves a stock no price panel can: its futures, deals and delivery only
    st["firsts"] = pd.DatetimeIndex([d.index[0] for d in ctx.bars.values() if len(d)])     # each stock's first day of prices in this run
    st["smap"] = ep._sector_map()                                                          # the sectors the trigger panel reads
    st["peers"] = Counter(v for v in st["smap"].values() if v)                             # stocks of each sector in MARS's own list
    try:
        from web import risk_sheet
        st["risk"] = risk_sheet
    except ImportError:
        st["risk"] = None
        ctx.say("The risk sheet's readings are blank: this pack does not hold the app's web folder.")
    if not (T.MEASURED_WEIGHTS and T.CALIBRATION and danger._FNS and danger._EXT_FNS):
        ctx.say("The pack is not whole: a file of the triggers' weights or 12-year verdicts is missing, so trigger scores or danger alarms are not the app's.")
    ctx.extra[NAME] = st
    return st


def _files(st, ps):
    ps.fo, ps.deals, ps.delivery = st["fo"], st["deals"], st["delivery"]
    return ps


def _panel(ctx, st, day):
    """The day's price panel, built as external_panels.live_prices builds the scan list's; None when it cannot serve.
    Kept for one day, with the sectors that day's flags need."""
    if st["day"] != day:
        pool, smap = ctx.pool(day, TAIL), ctx.cfg(MOM).sector_map
        both = pd.concat({t: d[["Close", "Volume"]] for t, d in pool.items()}, axis=1).sort_index()
        wide = {"close": both.xs("Close", axis=1, level=1), "volume": both.xs("Volume", axis=1, level=1)}
        have = wide["close"].notna()
        days = both.index[have.sum(axis=1) * 2 >= have.cummax().sum(axis=1)]            # a day fewer than half of the stocks have is no session
        frames = ep._frames(wide, days, days[-1]) if len(days) else {}
        ps = None
        if len(frames) >= ep.LIVE_MIN_STOCKS and len(frames) * 2 >= len(pool):
            ps = _files(st, ep.PanelSet(sources=("panel",), prices=frames))
            ps.index_s = ctx.cut("^NSEI", day)["Close"]
        else:
            ctx.say(f"The triggers that compare a stock with the market are blank on days with fewer than {ep.LIVE_MIN_STOCKS} stocks of 90 sessions of prices.")
        low = {c["sector"] for c in flags.compute_flags(pool, [], smap)["compressed_sectors"]}
        st.update(day=day, panel=ps, sectors=(Counter(smap.get(t) for t in pool), low), last=days[-1] if len(days) else None)
    return st["panel"]


def _session(ctx, st, day):
    """The market's last session before `day`: the last day half or more of the stocks have a bar for; Nifty's when no panel can say."""
    try:
        _panel(ctx, st, day)
        last = st.get("last") if st["day"] == day else None
    except Exception:                                       # noqa: BLE001  the triggers' own guard says what failed
        last = None
    if last is None:
        nifty = ctx.cut("^NSEI", day)
        last = nifty.index[-1] if nifty is not None and len(nifty) else None
    return last


def _externals(ctx, st, tr, prev):
    """The stock's readings against its sector, Nifty, futures and deals as of the session before the buy."""
    on, sym = str(prev.date()), ep._base_symbol(tr.ticker)
    sx = (_panel(ctx, st, tr.day) or st["bare"]).externals_at(tr.ticker, prev)
    if sx.asof not in (on, ""):                             # the panel ends on another session: its sector readings are not this buy's
        sx = st["bare"].externals_at(tr.ticker, prev)
    # one snapshot of today: on any earlier day it would read the future
    sx.earnings_days_away = sx.earnings_is_estimate = sx.analyst_net_revisions = sx.analyst_score = None
    if sx.index_asof != on:
        sx.index_close = None
    if sx.fut_oi is not None:
        oi = st["fo"][sym].loc[:prev]
        if sx.fo_asof != on or not comparable(sym, oi.index, oi["fut_oi"].to_numpy(), today=prev.date()):
            sx.fut_oi = sx.ce_oi = sx.pe_oi = None          # the file does not reach that day, or its days cannot be compared (today's rule)
    if st["deal_days"] is None or not st["deal_days"][0] <= prev <= st["deal_days"][1]:
        sx.deal_buy_recent = sx.deal_sell_recent = None     # outside the deal files: no row is no answer
        if st["deal_days"] and prev > st["deal_days"][1]:
            ctx.say("The four triggers that read futures open interest and large deals are blank for buys after early August 2026: the files that "
                    "come with the app end there (later days are only in MARS's database).")
    if sx.delivery_asof != on:
        sx.delivery_ratio = None
    return sx


def _triggers(d, sx) -> dict:
    v = T.stock_view(d, ext=sx)
    hits = v["hits"]
    out = {"T." + k: h for k, h in hits.items()}
    if not v["computable"]:                                 # too few bars for any price trigger: counts and gates would read a false "no"
        return out
    for fam, (key, _, _) in FAMILY.items():
        read = any(hits[t.id] is not None for t in T.TRIGGERS if t.family == fam)
        out["T.count." + key] = v["family_counts"].get(fam, 0) if read else None
    out.update({"T.score." + key: v["scores"].get(side) for side, (key, _, _) in SCORE.items()})        # a side with no weighted trigger has no score
    out["T.quality"] = v["data_quality"]
    out.update({"T." + g["id"]: {"PASS": True, "no": False}.get(g["status"]) for g in v["gates"]})
    rung = stage_for(v["family_counts"], [g["id"] for g in v["gates"] if g["status"] == "PASS"], held=False)
    out.update({"T.stage": STAGE_META[rung["stage"]]["label"], "T.stage_warn": rung["warn"]})
    return out


def _danger(ctx, st, d, sx, ticker) -> dict:
    seen = {}
    with de.capture(seen):                                  # the app's own record of each alarm: fired, quiet or not readable
        fired = danger.evaluate_stock(d, sx)
    out = {"D." + tid: {"passed": True, "failed": False}.get((seen.get("gates", {}).get("danger:" + tid) or {}).get("state")) for tid in danger.VERIFIED}
    if any(v is not None for v in out.values()):
        # MARS's list holds no other stock of this sector: the sector alarm can never be read for it, in MARS either, so it is left out as MARS leaves it
        alone = st["peers"].get(st["smap"].get(ticker), 0) < 2
        unread = [k for k, v in out.items() if v is None and not (alone and k == "D.T12W_0094")]
        if unread:                                          # MARS, with its own prices, may have read it: one more alarm changes the count, and under two the action
            ctx.say("On some buys a danger alarm could not be read from this run's prices (Nifty, or the stocks of its sector, had no bar for the "
                    "session before the buy): the count of alarms is blank there, and so is the action unless two other alarms fired.")
        out.update({"D.count": None if unread else len(fired),
                    "D.action": None if unread and len(fired) < 2 else ACTION[danger.plan(ticker, fired, auto=True).action]})
    return out


def _lens(ctx, tr, d) -> dict:
    cfg = ctx.cfg(MOM)
    floor = float(cfg.min_score_to_enter)
    score = scoring.score_for_mode(MOM, tr.ticker, d, None, {}, cfg, missing=None)[0]
    v = lens_v2.v2_view(tr.ticker, d, floor if score is None else score, EQUITY, ic=float(cfg.kelly_ic), stop_pct=abs(cfg.stop_loss_pct), floor=floor,
                        fraction=float(cfg.kelly_fraction), cap=float(cfg.kelly_max_pct))
    if v is None:
        return {}
    return {"L.edge": None if score is None else v["mu_pct"], "L.kelly": None if score is None else v["kelly_pct"], "L.vol": v["sigma_pct"] or None,
            "L.payoff": v["payoff_R"], "L.breakeven": 100 * v["breakeven_hit"], "L.impact": lens_v2.impact_bps(d, tr.ticket) or None,
            "L.trap": lens_v2.is_trap(v["flags"]) if len(d["Close"].dropna()) >= 70 else None}


def _risk(st, tr, long) -> dict:
    if st["risk"] is None:
        return {}
    r = st["risk"].reading(long)
    line = st["risk"].line(tr.ticker, tr.px, tr.ticket / tr.px, None, None, r, None, EQUITY)
    return {"K.atr": 100 * r["atr"] / r["close"] if r.get("atr") else None, "K.gap": 100 * r.get("gap", 0.0) if r.get("days", 0) > 1 else None,
            "K.of_day": None if line["of_day"] is None else 100 * line["of_day"]}


def _flags(ctx, st, tr, d) -> dict:
    _panel(ctx, st, tr.day)                                 # the day's sectors
    smap, (names, low) = ctx.cfg(MOM).sector_map, st["sectors"]
    own, sector = flags.compute_flags({tr.ticker: d}, [tr.ticker], smap), smap.get(tr.ticker)
    return {"G.cascade": bool(own["cascade"]), "G.f1": own["f1_held"][0]["confirmed"] if own["f1_held"] else None,
            "G.sector_rout": sector in low if sector and names[sector] >= 3 else None}


def _context(ctx, tr, d) -> dict:
    """The stock against Nifty over the same finished sessions, as of 09:15 on the buy day."""
    cfg, legs = ctx.cfg(MOM), (d[["Close"]].tail(40), ctx.cut("^NSEI", tr.day, 40)[["Close"]])
    for frame in legs:
        frame.attrs["interval"] = "1d"
    c = mc.compare(tr.ticker, legs[0], None, legs[1], {"sector_status": "unknown", "sector_reason": "no_stored_sector_index_offline"},
                   (tr.day + pd.Timedelta(hours=3, minutes=45)).to_pydatetime(), lookback=cfg.momentum_lookback_days, market_ticker=cfg.benchmark)
    return {"C.stock": c["stock"]["return_pct"], "C.nifty": c["market"]["return_pct"], "C.vs_nifty": c["stock_vs_market_pp"], "C.vs_sector": c["stock_vs_sector_pp"]}


def _register(ctx, st, tr, long) -> dict:
    nifty = ctx.cut("^NSEI", tr.day)["Close"]
    got = rv.stock_view(long, "", bench_close=nifty)        # no symbol: the company's figures are another family's
    out = {"R." + rid: r.state == "FIRED" if kind == "yesno" else r.value for rid, kind, _, _ in REGISTER
           if (r := got.get(rid)) is not None and r.state not in ("NA", "DATA_NEEDED")}
    if not len(nifty) or nifty.index[-1] != long.index[-1]:                             # the register pairs the two series bar by bar from the end
        out.update(dict.fromkeys(("R." + rid for rid in NIFTY_FED)))
        ctx.say("On some buys Nifty's prices do not end on the stock's last session before the buy: the register's items that set the stock "
                "beside Nifty are blank there.")
    # the page reads 2,600 sessions. With fewer, the two items that read the whole history are the app's only if these are all the prices the
    # stock has. A day of listing is a stock's own; a first day that five or more stocks share is where this run's prices were cut, and the page,
    # reading further back, would answer differently
    if len(long) < LONG:
        week, firsts = pd.Timedelta(days=7), st["firsts"]
        if len(firsts) < 5 or int(((firsts >= long.index[0] - week) & (firsts <= long.index[0] + week)).sum()) >= 5:
            out.update({"R.H-21": None, "R.H-22": None})
            ctx.say("Register items H-21 (boom or bust) and H-22 (calendar month) read about 10 years of prices; for some buys this run holds "
                    "fewer (the stock's prices start where the run's prices start), so the two are blank there.")
    return out


def compute(ctx: core.Ctx, tr: core.Trade) -> dict:
    out = dict.fromkeys(_KIND)
    st = ctx.extra.get(NAME) or prepare(ctx)
    long = ctx.cut(tr.ticker, tr.day, LONG)
    if long is None or len(long) < 2:
        ctx.say("A buy with no prices before its day has no trigger, alarm or lens reading.")
        return out
    d, prev = long.tail(TAIL), long.index[-1]
    last = _session(ctx, st, tr.day)
    if last is not None and prev < last:                    # an old bar would be read as the session before the buy
        ctx.say("A stock whose prices stop before the last session ahead of its buy (bars are missing) has no trigger, alarm or other reading here.")
        return out

    def part(what, work):
        try:
            return work()
        except Exception as e:                              # noqa: BLE001  one reading that fails must not stop the others
            ctx.say(f"{what} could not be read for some buys ({type(e).__name__}).")
            return {}

    sx = part("The triggers that compare a stock with its sector, Nifty, futures and deals", lambda: _externals(ctx, st, tr, prev)) or None
    for what, work in (("The triggers", lambda: _triggers(d, sx)), ("The danger alarms", lambda: _danger(ctx, st, d, sx, tr.ticker)),
                       ("The lens", lambda: _lens(ctx, tr, d)), ("The price shape", lambda: {"S.shape": (sp.shape(long.tail(1500)) or {}).get("label")}),
                       ("The risk sheet", lambda: _risk(st, tr, long)), ("The flags", lambda: _flags(ctx, st, tr, d)),
                       ("The stock against Nifty", lambda: _context(ctx, tr, d)), ("The register's price items", lambda: _register(ctx, st, tr, long))):
        out.update(part(what, work))
    return {k: None if v is None else bool(v) if _KIND[k] == "yesno" else num(v) if _KIND[k] == "number" else str(v) for k, v in out.items()}
