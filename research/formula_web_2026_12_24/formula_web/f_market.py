"""Market state and size: what the market looked like on the morning of each buy, what MARS's size rules give
for it, and what the closed trades alone say was held at that moment.

The day's readings (state, breadth, damage, flows, calendar) are taken once a day and kept; the damage throttle
remembers its fire dates, so it is replayed session by session from before the first buy."""
from __future__ import annotations

import bisect
import contextlib
from types import SimpleNamespace

import numpy as np
import pandas as pd

from .core import F, FII_TEXT, LABELS, SEGMENTS, Ctx, Trade, num

KEY, MOM = "market", "nifty200_momentum"
MS, CK, SZ, SC = "Market state", "Checks before a buy", "Size", "Score"
FIVE = "Momentum, Intraday, Short, Swing, Positional"
WARM = 30               # sessions replayed before the first buy: a damage fire stays on for 22 calendar days
STALE = 7               # days: MARS itself refuses a price older than this
FII_GAP = 5             # days between the newest flow row and the buy, beyond which the file does not cover the day
MONTHS14, YEAR1, YEARS2 = 434, 371, 737     # data._period_to_from_date: a month is 31 days, a year 366 and 5 more
CORR = 0.85             # the mark the scan passes to the correlation check (engine.scan); the function's own default is 0.70
GAP_BARS = 100          # enough bars for the 60-session gap
OWNER_ORDER = "OWNER_EXIT_5PCT"        # the one-time sale of 16 Dec 2026
UNKNOWN = "unknown"     # a closed trade with no segment on file: its own text would have named Momentum or Ocean, so it is one of FOUR;
#                         Intraday only when bought and sold within one day, since MARS sells every Intraday buy at 15:25
FOUR = ("intraday", "short", "swing", "positional")
HEALTH_LAG = 60         # days after a year end by which its accounts must be out; the app assumes 45 and notes that 45 can be early
NO_SEG = ("empty when a buy with no segment on file could change the answer: it may be Short, Swing or Positional, "
          "or Intraday when it was bought and sold within one day")
PASS = ("MARS compares only with the book as it stood before the pass that made this buy, and the file does not tell "
        "whether an earlier buy of the same day came from that same pass")
PANEL = "approx: the 191 measured stocks stand in for that day's scan list"
BOOK = "approx: buys still open are not in the file"
CRORE5 = "approx: the book is taken as Rs 5 crore, its starting size; its value on the day is not in the file"
STATES = {"bull_extension": "bull", "neutral": "neutral", "correction": "correction", "panic": "panic"}
EVENTS = {"rbi_mpc": "RBI policy day", "budget": "Union Budget", "election_general": "general election result",
          "election_state": "state election result", "expiry": "monthly expiry"}
KELLY = {"NO_SAMPLE": "no record yet: no cap", "NO_POSITIVE_EDGE": "no edge in the record: capped at the minimum", "ACTIVE": "edge measured: cap set"}
RAILS = {"ok": "let through", "vix_unknown": "VIX not known", "vix_knife": "VIX high and still rising", "damage_cluster_own_q90": "many stocks falling hard",
         "damage_reading": "damage reading missing", "fresh_20d_low": "new 20-day low", "no_reclaim_above_prior_high": "no close above the prior day's high",
         "too_short": "too little history", "danger": "a danger alarm fired", "ohlc_unreadable": "prices unreadable"}

R_BREADTH = ("Momentum picks 2015-2026: the band was fitted on the first half (picks outside it did 3.5 points better over 20 sessions "
             "than picks inside) and held on the second (1.6 points); never measured for the other segments")
R_REENTRY = "10 corrections 2015-2026: buying only after this sign gained 2.3% an episode against cash, the only dip rule of four that passed"
R_IFR = "Marks frozen on 2014-2026 prices: the throttle is on about two days in three; its effect on MARS's own buys was never tested"
R_DAMAGE = "Test of 9 Sep 2026: the reading reports falls already under way and did not foretell them (1.1 to 1.2 times chance)"
R_CLUSTER = ("Only the older fixed mark (21.3% of the stocks, judged day by day) was tested, on 9 Sep 2026: it did not foretell falls. This mark, the stocks' "
             "own 90th percentile on 5 of 10 days, was not in that test")
R_FII = "Test of 25 Aug 2026: none of seven foreign-flow signals held in both halves of 2007-2026"
R_VIXSIZE = "11,055 Momentum buys 2015-2026: not supported; buys made with VIX at 25 or more did best (+7.1%), where this rule halves the size"
R_KELLY = "A like rule was tested on Intraday, Aug-Nov 2026: it stayed out of all 435 later chances; no sizing rule was promoted"


def _formulas() -> list:
    stored, session = "MARS may have read a stored figure up to 10 days old", "exact when MARS scanned on every session"
    f = [
        F("MK.state", "Market state", MS, "label", "refuses a buy", rule="panic stops new scored buys; correction only keeps cash back",
          source="regime.classify, fed as regime.fetch_regime feeds it"),
        F("MK.refuse", "The market state would have refused this buy", MS, "yesno", "refuses a buy", FIVE,
          "panic refuses unless the VIX re-entry has fired, and so does a correction when 'Correction Brake On' is 1 in your settings (it is 0 as shipped); "
          "Ocean buys are exempt", "no", source="engine.scan: everest_ok or vix_reentry or brake_off",
          exact="today's rule: with the brake at 0, as shipped, a correction alone has not refused since 9 Aug 2026"),
        F("MK.nifty_200", "Nifty against its 200-day average (%)", MS, "number", "sizes a buy", rule="below 0 = correction; within 2 either way = neutral",
          good="high", source="regime.fetch_regime"),
        F("MK.off_high", "Nifty against its highest close of 252 sessions (%)", MS, "number", "sizes a buy",
          rule="-12 or lower = correction; -10 or lower with VIX above 25 = panic", good="high", source="regime.fetch_regime"),
        F("MK.vix", "India VIX", MS, "number", "refuses a buy", rule="above 25 with Nifty 10% off its high = panic", good="low", source="regime.fetch_regime"),
        F("MK.risk_off", "Sharp one-day fall of Nifty", MS, "yesno", "sizes a buy",
          rule="Nifty -2% in a day with VIX 15% above five sessions back, or -3.5% alone: correction at once, panic when Nifty is also 10% off its high",
          good="no", source="regime.lead_lag_risk_off"),
        F("MK.vix_reentry", "VIX has fallen back from its peak (re-entry)", MS, "yesno", "refuses a buy", FIVE,
          "VIX at or under 75% of its peak since Nifty went under its 200-day average; read only in correction or panic; "
          "lifts the panic stop and the breadth band", "yes", R_REENTRY, "regime.correction_episode_start, regime.vix_crush_ok",
          "today's rule: the peak is counted from the start of the correction since 2 Oct 2026"),
        F("MK.reserve", "Cash kept back by the market state (% of the book)", MS, "number", "sizes a buy",
          rule="0 in bull and neutral, 20 in correction, 40 in panic", source="risk_v2.dynamic_cash_reserve_pct"),
        F("MK.breadth", "Breadth: stocks above their own 200-day average (%)", MS, "number", "refuses a buy", FIVE,
          "40 to under 65 refuses; under 40 or from 65 buys", record=R_BREADTH, source="regime.compute_breadth on breadth.study_panel",
          exact=f"exact on the 191 stocks; {stored}"),
        F("MK.breadth_refuse", "The breadth band would have refused this buy", MS, "yesno", "refuses a buy", FIVE,
          "breadth 40 to under 65 refuses; the VIX re-entry lifts it; Ocean buys are exempt", "no", R_BREADTH, "engine._breadth_gate_blocks",
          f"today's rule: this band since 9 Sep 2026, all five segments since 16 Sep, the 191 stocks since 16 Oct; {stored}"),
        F("MK.ifr_mult", "Damage throttle: share of the size kept", MS, "number", "sizes a buy",
          rule="0.5 = buys halved, never under Rs 1.5 lakh, for 22 days after a fire; 1 = full size", good="high", record=R_IFR,
          source="ifr.check_damage_cluster, replayed session by session", exact=f"today's rule: fixed marks since 2 Oct 2026; {session}"),
        F("MK.ifr_on", "Damage throttle was on", MS, "yesno", "sizes a buy",
          rule="fires when on 5 of 10 days over 48.4% of the 191 stocks had a 3% one-day fall within five days, "
               "or when such falls outweigh 3% rises (share above 0.631)",
          good="no", record=R_IFR, source="ifr.check_damage_cluster, replayed session by session",
          exact=f"today's rule: fixed marks since 2 Oct 2026; {session}"),
        F("MK.damage", "Stocks whose worst 3-day move of the last five days was -3% or worse (%)", MS, "number", "shown only", record=R_DAMAGE,
          source="internals.damage_reading", exact=PANEL),
        F("MK.damage_cluster", "Damage cluster: 5 of the last 10 days above the stocks' own high mark", MS, "yesno", "refuses a buy", "Ocean",
          "yes refuses Ocean buys (the high mark is the 90th percentile of the same readings)", "no", R_CLUSTER,
          "internals.damage_reading, engines.ocean.crash_guard_market", f"{PANEL}; today's rule: since 4 Oct 2026"),
    ]
    for n in (20, 60):
        f += [F(f"MK.gap{n}", f"Nifty minus the typical stock over {n} sessions (points)", MS, "number", "shown only", source="market_gap.reading", exact=PANEL),
              F(f"MK.ahead{n}", f"Stocks ahead of Nifty over {n} sessions (%)", MS, "number", "shown only", source="market_gap.reading", exact=PANEL),
              F(f"MK.narrow{n}", f"Narrow rally over {n} sessions", MS, "yesno", "shown only",
                rule="Nifty up, 5 points or more ahead of the typical stock, under 40% of stocks ahead (assumed marks)",
                source="market_gap.state_for", exact=PANEL)]
    fii, scored = FII_TEXT, "Intraday, Short, Swing, Positional"
    f += [
        F("MK.fii5", "Foreign investors' net buying, last five days on file (Rs crore)", MS, "number", "refuses a buy", scored,
          "moves the news part of the score: +5,000 crore = 90, -5,000 = 10, a straight line between", "high", R_FII,
          "signals.flows.fii_net_last_n_days", fii),
        F("MK.fii_score", "Foreign flow score (10 to 90)", MS, "number", "refuses a buy", scored,
          "adds (score - 50) x 0.4 to the news part of the segment's score", "high", R_FII, "signals.flows.fii_flow_score",
          f"{fii}; today's rule: a straight line since 2 Oct 2026"),
        F("MK.event_days", "Days to the next market event on MARS's calendar", MS, "number", "shown only",
          rule="a Budget or an election result within 3 days stops buys; RBI days and expiries do not",
          source="calendars.upcoming_events", exact="today's rule: the calendar as typed today"),
        F("MK.event", "The next market event", MS, "label", "shown only", source="calendars.upcoming_events",
          exact="today's rule: the calendar as typed today"),
        F("CK.held", "The stock was already held", CK, "yesno", "refuses a buy", rule="one holding a stock", good="no",
          source="engine.scan: already_held", exact=BOOK),
        F("CK.corr", "Highest 60-day correlation with a stock held then", CK, "number", "refuses a buy", rule="above 0.85 refuses", good="low",
          source="risk_v2.correlation on risk_v2.daily_returns",
          exact=f"{BOOK}; buys made earlier the same day are counted, though {PASS}"),
        F("CK.corr_refuse", "Too alike a held stock: the 0.85 mark would have refused this buy", CK, "yesno", "refuses a buy",
          rule="60-day correlation above 0.85 with any held stock", good="no", source="risk_v2.correlation_gate_blocks",
          exact=f"{BOOK}, so a no can miss one; empty when the only stock too alike was bought earlier the same day by a segment "
                f"that shares this buy's pass: {PASS}"),
        F("CK.losers", "Losing rule sales earlier the same day, all segments", CK, "number", "shown only",
          rule="the loss halt counts these inside one segment; square-offs, the owner's own sales and the book-wide brakes are not counted", good="low",
          source="risk_v2.counts_toward_loss_halt", exact=f"{BOOK}; a buy sold in parts counts at its last sale"),
        F("CK.loss_halt", "The loss halt would have refused this buy", CK, "yesno", "refuses a buy",
          rule="the segment stops for the day at 2 losing rule sales, or 10% of its open buys plus those losers if that is more", good="no",
          source="risk_v2.ConsecutiveLossTracker.halted",
          exact=f"{BOOK}; a buy sold in parts counts at its last sale; {NO_SEG}; today's rule: by segment since 21 Oct 2026"),
        F("CK.intraday_cap", "Intraday's 10-buy limit would have refused this buy", CK, "yesno", "refuses a buy", "Intraday",
          "10 Intraday buys open at once at most", "no", source="engine._intraday_entry_rule (no function to import: rule copied)",
          exact=f"{BOOK}; {NO_SEG}; today's rule: since 27 Nov 2026"),
        F("CK.intraday_rebuy", "Stopped out of this stock the same day: Intraday would have refused the re-buy", CK, "yesno", "refuses a buy", "Intraday",
          "no second Intraday buy of a stock after its stop or trail sold it that day", "no",
          source="engine._intraday_entry_rule (no function to import: rule copied)",
          exact="today's rule: since 27 Nov 2026; empty when the stock was bought and stopped out that same day with no segment on file "
                "(it may or may not have been an Intraday buy)"),
        F("CK.drawdown", "The drawdown brake would have refused this buy", CK, "yesno", "refuses a buy",
          rule="no new buys once the book is 8% under its peak; sizes cut to 75% from 5%", good="no", source="risk_v2.DrawdownGovernor",
          exact="never offline: the book's value on each day is not in the file"),
        F("OC.market_ok", "Ocean: the market checks let the buy through", CK, "yesno", "refuses a buy", "Ocean",
          "refused while VIX is above its 120-day high mark and rising (unless it has fallen 25% from its peak), or on a damage cluster", "yes",
          source="engines.ocean.crash_guard_market", exact=f"{PANEL}; today's rule: since 4 Oct 2026"),
        F("OC.market_why", "Ocean: what the market checks said", CK, "label", "refuses a buy", "Ocean", source="engines.ocean.crash_guard_market",
          exact=f"{PANEL}; today's rule: since 4 Oct 2026"),
        F("OC.stock_ok", "Ocean: the stock checks let the buy through", CK, "yesno", "refuses a buy", "Ocean",
          "no new 20-day low, a close above the prior day's high, no danger alarm", "yes",
          source="engines.ocean.crash_guard_stock, danger.evaluate_stock",
          exact="approx: the sector and index alarms are not read here; today's rule: since 26 Aug 2026"),
        F("OC.stock_why", "Ocean: what the stock checks said", CK, "label", "refuses a buy", "Ocean", source="engines.ocean.crash_guard_stock",
          exact="approx: the sector and index alarms are not read here; today's rule: since 26 Aug 2026"),
    ]
    for seg in SEGMENTS:
        score = ("the score recomputed on that day's prices" if seg == MOM else
                 "the score MARS stored at the buy (its news, earnings and analyst parts cannot be rebuilt)")
        how = f"{CRORE5}; uses {score}; read only for a buy whose segment is on file; today's rule: since 10 Sep 2026"
        cut = "; before " + ("the measured cap, " if seg == MOM else "") + "the damage throttle and the cash limits, which can make the real buy smaller"
        f += [F(f"SZ.slab.{seg}", f"Size the score rule gives as a {LABELS[seg]} buy (Rs)", SZ, "number", "sizes a buy", LABELS[seg],
                "Rs 1.5 lakh at least, 5% of the book at most, more for a higher score and a calmer stock; a score at or under the floor gets nothing",
                source="sizing.position_notional_for", exact=how),
              F(f"SZ.paid.{seg}", f"Rupees paid against that size, as a {LABELS[seg]} buy (1 = the same)", SZ, "number", "sizes a buy", LABELS[seg],
                source="sizing.position_notional_for", exact=how + cut)]
    kelly = ("only the trades of this file sold before the buy, a buy sold in parts counted once; "
             "today's rule: Momentum only since 5 Oct 2026, a cap and never a refusal since 30 Nov")
    f += [
        F("SZ.ocean", "Ocean's fixed size (Rs)", SZ, "number", "sizes a buy", "Ocean", "every Ocean buy is one fixed size",
          source="config.ocean_position_value", exact="today's rule: Rs 1,68,750 since 30 Aug 2026"),
        F("SZ.ocean_paid", "Rupees paid against Ocean's fixed size (1 = the same)", SZ, "number", "sizes a buy", "Ocean",
          source="config.ocean_position_value", exact="today's rule: Rs 1,68,750 since 30 Aug 2026"),
        F("SZ.vix_mult", "VIX size multiplier it would have had", SZ, "number", "tested, not used", FIVE,
          "1.15 under VIX 12, 1 to 16, 0.80 to 20, 0.65 to 25, 0.50 from 25; switched off in MARS", record=R_VIXSIZE,
          source="sizing.vix_size_multiplier"),
        F("SZ.kelly", "Measured record of Momentum sales before this buy", SZ, "label", "sizes a buy", "Momentum",
          "from the win rate and the win-to-loss size of rule sales: no edge caps the buy at Rs 1.5 lakh, an edge caps it at its share of the book",
          record=R_KELLY, source="measured_kelly.measure", exact=f"approx: {kelly}"),
        F("SZ.kelly_share", "Measured cap for one stock (% of the book)", SZ, "number", "sizes a buy", "Momentum", good="high", record=R_KELLY,
          source="measured_kelly.measure", exact=f"approx: {kelly}"),
        F("SZ.kelly_cap", "Measured cap for this buy (Rs)", SZ, "number", "sizes a buy", "Momentum", "never under Rs 1.5 lakh", record=R_KELLY,
          source="engine._measured_kelly_cap", exact=f"{CRORE5}; {kelly}"),
        F("SZ.open", "Buys open at this buy", SZ, "number", "shown only", source="the closed trades", exact=BOOK),
        F("SZ.open_seg", "Buys open in the same segment", SZ, "number", "sizes a buy",
          rule="Intraday holds 10 buys and 10% of the book at most; Ocean has its own slots", source="category_budget.category_of",
          exact=f"{BOOK}; a buy with no segment on file is never counted as Momentum or Ocean (their own text names those); {NO_SEG}"),
        F("SZ.open_sector", "Buys open in the same sector", SZ, "number", "refuses a buy",
          rule="12 in one sector refuses the next; a stock with no sector on MARS's list is exempt", good="low", source="risk.can_open", exact=BOOK),
        F("SZ.sector_refuse", "The 12-a-sector limit would have refused this buy", SZ, "yesno", "refuses a buy", rule="12 buys open in the stock's sector",
          good="no", source="risk.can_open: sector_cap_reached", exact=f"{BOOK}, so a no can miss some"),
    ]
    no_book = "the book's value and every open buy are not in the file"
    for key, name, rule, why in (
            ("cash", "The cash kept back would have refused this buy", "money in open buys may not pass the book less the market state's reserve",
             "the cash and every open buy on the day are not in the file"),
            ("sector_money", "The 25%-of-the-book-in-one-sector limit would have refused this buy", "at most 25% of the book in one sector", no_book),
            ("heat", "The risk-at-stop limit would have cut or refused this buy", "all open buys falling to their stops may cost 25% of the book at most",
             "the stops of the open buys are not in the file"),
            ("share", "The segment's share of the book would have refused this buy",
             "Intraday may hold 10% of the book, Ocean its own reserve; the other four have no ceiling", no_book)):
        f.append(F(f"SZ.{key}", name, SZ, "yesno", "refuses a buy", rule=rule, good="no", source="risk.can_open", exact=f"never offline: {why}"))
    f += [
        F("OC.below200", "Ocean: price against its 200-day average (%)", SC, "number", "refuses a buy", "Ocean", "-30 or lower", "low",
          source="engines.ocean.evaluate"),
        F("OC.weekly_rsi", "Ocean: weekly RSI", SC, "number", "refuses a buy", "Ocean", "under 25", "low", source="engines.ocean.weekly_rsi"),
        F("OC.climax", "Ocean: biggest day's volume of the last five against the 20-day average", SC, "number", "refuses a buy", "Ocean",
          "3 times or more", "high", source="engines.ocean.climax_volume_ratio"),
        F("OC.selected", "Ocean: all three price rules were met", SC, "yesno", "refuses a buy", "Ocean",
          "30% under the 200-day average, weekly RSI under 25, a 3-times volume day", "yes", source="engines.ocean.evaluate",
          exact="exact for the price rules; the company-health rule is read apart"),
        F("OC.health", "Ocean: the company-health rule was met", SC, "yesno", "refuses a buy", "Ocean",
          "debt under half of equity and free cash flow above zero in the latest year", "yes", source="engines.ocean.survival_check",
          exact="approx: a year's accounts are counted as known 60 days after its end, the longest a company has for its annual results "
                "(their real date is not on file); MARS reads its newest"),
    ]
    return f


FORMULAS = _formulas()
IDS = tuple(x.id for x in FORMULAS)


# ---------------------------------------------------------------- small tools

def _try(ctx: Ctx, what: str, fn):
    """A reading that fails is said once and left empty, never guessed."""
    try:
        return fn()
    except Exception as e:                                  # noqa: BLE001
        ctx.say(f"Market and size: {what} could not be read ({type(e).__name__})")
        return None


@contextlib.contextmanager
def _swap(obj, **new):
    """Put attributes in place for one call of the app and take them out again."""
    old = {k: getattr(obj, k) for k in new}
    for k, v in new.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


def _since(x, day, days: int):
    """The rows of the last `days` calendar days: how far back MARS's own load of that length reaches."""
    return None if x is None else x[x.index >= pd.Timestamp(day) - pd.Timedelta(days=days)]


def _recent(x, day) -> bool:
    return x is not None and len(x) > 0 and (pd.Timestamp(day) - x.index[-1]).days <= STALE


def _span(ctx: Ctx, ticker: str, day, days: int):
    """The stock's bars before `day`, from `days` calendar days back: the same rows as _since, without a scan of the frame."""
    df = ctx.cut(ticker, day)
    return None if df is None else df.iloc[int(df.index.searchsorted(pd.Timestamp(day) - pd.Timedelta(days=days), side="left")):]


def _stock(ctx: Ctx, tr: Trade, tail: int = 0):
    """The bought stock's bars before the buy, or None when they stop over a week before it: MARS refuses to buy
    on such prices (engine.scan, data_age), and a size or a correlation read on them would pass for the day's."""
    x = ctx.cut(tr.ticker, tr.day, tail)
    if x is None or not len(x):
        return None
    if not _recent(x, tr.day):
        ctx.say("The prices of some bought stocks stop more than a week before the buy: size, correlation and Ocean's price rules are left empty for those buys.")
        return None
    return x


# ---------------------------------------------------------------- once a run

def prepare(ctx: Ctx) -> dict:
    from trading import breadth
    st = ctx.extra[KEY] = {"days": {}, "kelly": {}, "fund": None}
    st["panel"] = tuple(t for t in (ctx.panel or sorted(breadth.study_panel())) if t in ctx.bars)
    st["flows"] = _try(ctx, "the foreign-flow file", _flows) or []
    stubs = st["stubs"] = _try(ctx, "the closed trades", lambda: _stubs(ctx.trades)) or []
    st["outs"] = [s.out for s in stubs]
    st["when"], st["out"] = (np.array([getattr(s, k).to_datetime64() for s in stubs], dtype="datetime64[ns]") for k in ("when", "out"))
    st["ifr"] = _try(ctx, "the damage throttle", lambda: _ifr_replay(ctx, st["panel"])) or {}
    if any(s.cat == UNKNOWN for s in stubs):
        ctx.say("Some buys have no segment on file (a trade's own text tells only Momentum, Ocean and an Intraday square-off). For the loss "
                "halt, Intraday's two limits and the count of open buys in a segment such a buy is counted in none; where it could change one, that reading is left empty. "
                "A buy held overnight is never taken for an Intraday buy.")
    ctx.say("Sizes are counted on a book of Rs 5 crore, its starting size: the book's value on each day is not in the trades file.")
    ctx.say("What was held at each buy is rebuilt from the closed trades alone: buys still open are not in the file.")
    return st


def _flows() -> list:
    from .core import fii_rows
    return fii_rows()                                       # newest first


def _stubs(trades) -> list:
    """The closed trades in the shape of the app's own trade records, oldest sale first."""
    from trading import category_budget as cb
    out = []
    for t in trades:
        tags = [x for x in str(t.tags).split(",") if x]
        s = SimpleNamespace(ticker=t.ticker, qty=t.qty, entry_price=t.raw_px, net_pnl=t.net, reason=t.reason, mode=t.seg if t.seg in SEGMENTS else "",
                            tags=tags + ["ocean"] * (t.seg == "ocean" and "ocean" not in tags), reasoning=t.reasoning, when=t.when, out=t.out)
        s.cat = cb.category_of(s) if t.seg else UNKNOWN     # the app reads a blank as Momentum; here a blank only means the file does not say
        out.append(s)
    return sorted(out, key=lambda s: s.out)


def _ifr_replay(ctx: Ctx, panel) -> dict:
    """{session: the throttle's reading that morning}. The reading depends on the dates of earlier fires, so the
    sessions are walked in order from WARM sessions before the first buy. The two market series are worked out once
    by the app's own functions (each day's figure uses only bars up to that day) and handed to its check cut to
    before the session; the check then needs only the names. Calling it on 191 frames afresh for every session
    gives the same reading (the test does so) and takes half a minute."""
    from trading import ifr
    days = sorted({t.day for t in ctx.trades})
    if not days:
        return {}
    names = [t for t in panel if ifr.FROZEN is None or t in ifr.FROZEN["tickers"]]
    if ifr.FROZEN is None:
        ctx.say("The damage throttle's frozen marks were not found: it was read on marks taken from the prices themselves, as MARS falls back to.")
    hist = {t: ctx.cut(t, days[-1]) for t in names}
    first = {t: d.index[0] for t, d in hist.items() if len(d)}
    down, up = ifr.compute_market_tail_down3_5d(hist), ifr.compute_market_tail_up3_5d(hist)
    sessions = down.index.union(pd.DatetimeIndex(days))
    out, fire, ratio_fire = {}, None, None
    for s in sessions[max(0, int(sessions.searchsorted(days[0])) - WARM):]:
        i, j = int(down.index.searchsorted(s)), int(up.index.searchsorted(s))
        d, u = down.iloc[max(0, i - 500):i], up.iloc[max(0, j - 500):j]         # two years, the scan's own load
        with _swap(ifr, compute_market_tail_down3_5d=lambda h: d, compute_market_tail_up3_5d=lambda h: u):
            snap = ifr.check_damage_cluster({t: None for t, a in first.items() if a < s}, now=s.to_pydatetime(),
                                            last_fire_date=fire, ratio_last_fire_date=ratio_fire)
        fire, ratio_fire = snap.last_fire_date, snap.ratio_last_fire_date
        out[s] = snap
    return out


# ---------------------------------------------------------------- once a day

def _day(ctx: Ctx, st: dict, day) -> dict:
    if day not in st["days"]:
        st["days"][day] = _read_day(ctx, st, day)
    return st["days"][day]


def _read_day(ctx: Ctx, st: dict, day) -> dict:
    """Every reading that is the same for all buys of one day, each on bars before that day."""
    o, d, cfg = {}, {"rets": {}}, ctx.cfg(MOM)
    d["out"] = o
    pool = ctx.pool(day)
    panel = {t: pool[t] for t in st["panel"] if t in pool and _recent(pool[t], day)}        # an old close is not that day's vote (breadth.PANEL_STALE_DAYS)
    nifty, vix = ctx.cut("^NSEI", day), ctx.vix_before(day)
    if not _recent(nifty, day):
        ctx.say("Nifty prices do not reach some buy days: the market state is left empty there.")
        nifty = None
    if not _recent(vix, day):
        ctx.say("India VIX prices do not reach some buy days: VIX and the market state are left empty there.")
        vix = None
    d["vix"] = vix
    if len(panel) < 150:                                    # under breadth.PANEL_MIN_SAMPLE the 191 no longer speak for the market
        ctx.say("Fewer than 150 of the 191 measured stocks have prices in the week before some buy days: breadth, the damage readings, "
                "the damage throttle and the gap to Nifty are left empty there.")
        panel = {}

    fii = _try(ctx, "foreign flows", lambda: _fii(st["flows"], day))
    if fii:
        o["MK.fii5"], o["MK.fii_score"] = fii
    if nifty is not None:
        o.update(_try(ctx, "the market state", lambda: _state(cfg, day, nifty, vix, o.get("MK.fii5"), d)) or {})
    o.update(_try(ctx, "breadth", lambda: _breadth(cfg, panel, d)) or {})
    snap = st["ifr"].get(day)
    if snap is not None and panel and not snap.reason.startswith("insufficient"):       # without fresh prices the replay only repeats old readings
        o["MK.ifr_mult"], o["MK.ifr_on"] = float(snap.sizing_multiplier), bool(snap.active)
    if panel:
        o.update(_try(ctx, "the damage reading", lambda: _damage(ctx, panel, day, d)) or {})
    if panel and nifty is not None:
        o.update(_try(ctx, "Nifty against the typical stock", lambda: _gap(panel, nifty)) or {})
    o.update(_try(ctx, "the calendar", lambda: _calendar(day)) or {})
    return d


def _state(cfg, day, nifty, vix, fii5, d: dict) -> dict:
    """regime.fetch_regime line for line, on bars before the day, then what the scan does with the state."""
    from trading import regime as rg, risk_v2
    nifty_s, vix_s = _since(nifty, day, MONTHS14)["Close"], _since(vix, day, MONTHS14)
    close, last_vix = rg._safe_last(nifty_s), rg._safe_last(vix_s)
    c = nifty_s.dropna()
    dma = float(c.rolling(200).mean().iloc[-1]) if len(c) >= 200 else None
    high = float(c.iloc[-252:].max()) if len(c) else 0.0
    off = (close - high) / high * 100 if high > 0 and close is not None else None
    risk_off, _ = rg.lead_lag_risk_off(nifty_s, vix_s)
    name, everest, _, _, _, why = rg.classify(close, dma, off, last_vix, fii5, risk_off)
    if close is None or "insufficient data" in why:         # MARS does not act on such a reading either
        return {}
    parts = {"MK.nifty_200": None if dma is None else (close / dma - 1) * 100, "MK.off_high": off, "MK.vix": last_vix}
    if last_vix is None:                                    # without VIX a panic cannot be told from a correction: no state is named
        return parts
    reentry = False
    if not everest and cfg.correction_vix_reentry:          # read only then, on two years, as the scan does
        start = rg.correction_episode_start(_since(nifty, day, YEARS2)["Close"])
        v = _since(vix, day, YEARS2)
        reentry = bool(start is not None and v is not None and len(v) and rg.vix_crush_ok(v, since=start))
    brake_off = name == "correction" and not cfg.correction_brake_enabled
    d["reentry"], d["refuse"] = reentry, not (everest or reentry or brake_off)
    return {**parts, "MK.state": STATES.get(name, name), "MK.risk_off": bool(risk_off), "MK.vix_reentry": reentry,
            "MK.reserve": risk_v2.dynamic_cash_reserve_pct(name, floor=0.0) * 100}


def _breadth(cfg, panel: dict, d: dict) -> dict:
    from trading import breadth as br, regime as rg
    frac, n = rg.compute_breadth(panel)
    if frac is None or n < br.PANEL_MIN_SAMPLE:             # MARS then reads its whole scan list, which no file holds
        return {}
    banned = bool(cfg.breadth_gate_enabled) and n >= cfg.breadth_min_sample and cfg.breadth_block_low <= frac < cfg.breadth_block_high
    d["breadth_refuse"] = False if not banned else None if d.get("reentry") is None else not d["reentry"]
    return {"MK.breadth": frac * 100}


def _damage(ctx: Ctx, names, day, d: dict) -> dict:
    """On the two years of bars the Momentum scan loads (Ocean is read inside that scan): the high mark is the
    90th percentile of the loaded window, so a shorter window gives another answer on some days."""
    from trading import internals
    r = internals.damage_reading({t: _span(ctx, t, day, YEARS2) for t in names})
    d["damage"] = r
    if internals.freshness(r, today=day.date().isoformat()) != "fresh":
        return {}
    return {"MK.damage": r["value"] * 100, "MK.damage_cluster": bool(r["q90_cluster"])}


def _gap(panel: dict, nifty) -> dict:
    from trading import market_gap
    g = market_gap.reading({t: x.iloc[-GAP_BARS:] for t, x in panel.items()}, nifty.iloc[-GAP_BARS:]) or {"windows": {}}
    o = {}
    for n, w in g["windows"].items():
        o[f"MK.gap{n}"], o[f"MK.ahead{n}"], o[f"MK.narrow{n}"] = float(w["gap_points"]), w["beat_share"] * 100, w["state"] == "narrow"
    return o


def _fii(rows: list, day):
    """(five-day net, score) as the scan works them out, from the rows of the file dated before the buy."""
    from trading.signals import flows
    before = [r for r in rows if r.trade_date < day.date()]
    if not before or (day.date() - before[0].trade_date).days > FII_GAP:
        return None
    window = [r for r in before if (before[0].trade_date - r.trade_date).days <= flows.WINDOW_REACH_DAYS]
    net = flows.fii_net_last_n_days(window, 5)
    return net, flows.fii_flow_score(net, days=min(len(window), 5) or 5)


def _calendar(day) -> dict:
    from trading import calendars
    nxt = next((e for e in calendars.upcoming_events(day.date(), lookahead_days=45) if e.impact == "system_wide"), None)
    return {} if nxt is None else {"MK.event_days": float((nxt.event_date - day.date()).days), "MK.event": EVENTS.get(nxt.event_type, nxt.event_type)}


# ---------------------------------------------------------------- each buy

def compute(ctx: Ctx, tr: Trade) -> dict:
    out = dict.fromkeys(IDS)
    st = ctx.extra.get(KEY) or prepare(ctx)
    d = _try(ctx, "the day's market readings", lambda: _day(ctx, st, tr.day)) or {"out": {}, "rets": {}}
    out.update(d["out"])
    ocean = tr.seg == "ocean"
    # Ocean's dip buys are not scored buys: the panic stop and the breadth band do not apply to them
    out["MK.refuse"] = False if ocean else d.get("refuse")
    out["MK.breadth_refuse"] = False if ocean else d.get("breadth_refuse")
    for what, fn in (("the size rules", _size), ("the measured record", _kelly), ("the book at the buy", _book)) + ((("the Ocean rules", _ocean),) if ocean else ()):
        out.update(_try(ctx, what, lambda: fn(ctx, st, tr, d)) or {})
    return out


def day_state(ctx: Ctx, day) -> dict:
    """For the other families: the day's breadth (%), and whether the breadth band and the market state would have
    refused a scored buy that day (True, False, or None when it cannot be read). The same per-day readings as
    MK.breadth, MK.breadth_refuse and MK.refuse of a buy that is not Ocean's; safe before or after prepare()."""
    try:
        st = ctx.extra.get(KEY) or prepare(ctx)
        d = _day(ctx, st, pd.Timestamp(day).normalize())
        return {"breadth": d["out"].get("MK.breadth"), "breadth_refuse": d.get("breadth_refuse"), "panic_refuse": d.get("refuse")}
    except Exception as e:                                  # noqa: BLE001
        ctx.say(f"Market and size: the day's market readings could not be read ({type(e).__name__})")
        return {"breadth": None, "breadth_refuse": None, "panic_refuse": None}


def _size(ctx, st, tr, d) -> dict:
    from trading import scoring, sizing
    o = {"SZ.vix_mult": sizing.vix_size_multiplier(d["out"].get("MK.vix"))}
    if tr.seg == "ocean":
        rs = float(ctx.cfg(MOM).ocean_position_value)
        return {"SZ.ocean": rs, "SZ.ocean_paid": tr.ticket / rs if rs > 0 else None}      # the VIX multiplier never touches Ocean's size
    hist = _stock(ctx, tr, 500)
    if hist is None:
        return o
    for seg in (tr.seg,) if tr.seg in SEGMENTS else ():     # with no segment on file the stored score is on no known scale: no size is read
        cfg = ctx.cfg(seg)
        score = scoring.score_for_mode(MOM, tr.ticker, hist, None, {}, cfg, missing=None)[0] if seg == MOM else tr.entry_score
        if score is None:
            continue
        rs, _ = sizing.position_notional_for(cfg, float(cfg.starting_capital), score=float(score), close=hist["Close"].dropna())
        o[f"SZ.slab.{seg}"], o[f"SZ.paid.{seg}"] = float(rs), tr.ticket / rs if rs > 0 else None
    return o


def _kelly(ctx, st, tr, d) -> dict:
    """The scan's own call (engine._measured_kelly), on the trades of the file sold before this buy and no later one."""
    from trading import measured_kelly as mk
    from trading.engine import TradingEngine
    cfg = ctx.cfg(MOM)
    modes = tuple(cfg.measured_kelly_modes or ())
    if tr.seg != MOM or not cfg.measured_kelly_enabled or (modes and MOM not in modes):
        return {}
    n = bisect.bisect_left(st["outs"], tr.when)
    if n not in st["kelly"]:
        st["kelly"][n] = mk.measure(st["stubs"][:n], fraction=float(cfg.kelly_fraction or 0.29), min_trades=int(cfg.measured_kelly_min_trades or 0),
                                    full_confidence=int(cfg.measured_kelly_full_confidence or 300), clip_pct=mk.live_clip_pct(), category=MOM if modes else None)
    r = st["kelly"][n]
    return {"SZ.kelly": KELLY.get(r.status, r.status), "SZ.kelly_share": None if r.fraction is None else r.fraction * 100,
            "SZ.kelly_cap": num(TradingEngine._measured_kelly_cap(r, cfg, float(cfg.starting_capital)))}


def _may_be(s, cat, day) -> bool:
    """Could this trade with no segment on file belong to segment `cat`? Never to Momentum or Ocean (their own text
    names those); to Intraday only when it was bought on `day`, for MARS sells every Intraday buy at 15:25."""
    return s.cat == UNKNOWN and cat in FOUR and (cat != "intraday" or s.when.normalize() == day)


def _halted(rv, cfg, tr, sold, held, cat: str, in_cat: int, unknown_as_cat: bool) -> bool:
    """The app's own loss-halt count for the buy's segment; `unknown_as_cat` takes the losers that may be of that segment as its own."""
    tracker = rv.ConsecutiveLossTracker()
    for s in sold:
        tracker.record_close(tr.day.date(), s.net_pnl, reason=s.reason, category=cat if unknown_as_cat and _may_be(s, cat, tr.day) else s.cat)
    back = [s for s in sold if s.reason == OWNER_ORDER]      # the app counts these as still open that day (engine._owner_order_sold_on)
    in_cat += sum(s.cat == cat for s in back)
    return bool(tracker.halted(today=tr.day.date(), open_positions=len(held) + len(back), category=cat, open_in_category=in_cat,
                               scope=getattr(cfg, "loss_halt_scope", "category")))


def _same_pass(tr: Trade, s) -> bool:
    """Could the scan that made this buy have made that one too, earlier the same day? One scan buys for one segment
    (Ocean's dips are bought inside the Momentum scan); a buy with no segment on file is one of FOUR."""
    if s.when.normalize() != tr.day:
        return False
    a, b = ("m" if c in (MOM, "ocean") else c or UNKNOWN for c in (tr.seg, s.cat))
    return a == b or (UNKNOWN in (a, b) and "m" not in (a, b))


def _book(ctx, st, tr, d) -> dict:
    """What the closed trades say was open at this buy: bought before it and sold after it."""
    from trading import risk_v2 as rv
    cfg, when = ctx.cfg(tr.seg), tr.when.to_datetime64()
    held = [st["stubs"][i] for i in np.flatnonzero((st["when"] < when) & (st["out"] > when))]
    sold = [st["stubs"][i] for i in np.flatnonzero((st["out"] < when) & (st["out"] >= tr.day.to_datetime64()))]
    cat = "ocean" if tr.seg == "ocean" else tr.seg or None
    in_cat = sum(s.cat == cat for s in held)
    maybe = sum(_may_be(s, cat, tr.day) for s in held)      # open buys that may or may not be of this buy's segment
    o = {"SZ.open": float(len(held)), "SZ.open_seg": float(in_cat) if cat and not maybe else None, "CK.held": any(s.ticker == tr.ticker for s in held),
         "CK.losers": float(sum(s.net_pnl < 0 and rv.counts_toward_loss_halt(s.reason) for s in sold))}

    sector = cfg.sector_map.get(tr.ticker, "Unknown")
    if sector != "Unknown":                                 # a stock with no sector on MARS's list is exempt from the limit
        same = sum(cfg.sector_map.get(s.ticker, "Unknown") == sector for s in held)
        o["SZ.open_sector"], o["SZ.sector_refuse"] = float(same), same >= cfg.max_sector_positions
    else:
        o["SZ.sector_refuse"] = False

    if cat in FOUR:                                         # fewest losers with most open buys, then most losers with fewest open: yes, no, or not known
        maybe += sum(s.reason == OWNER_ORDER and _may_be(s, cat, tr.day) for s in sold)       # the app counts those sales as open that day too
        o["CK.loss_halt"] = (True if _halted(rv, cfg, tr, sold, held, cat, in_cat + maybe, False) else
                             False if not _halted(rv, cfg, tr, sold, held, cat, in_cat, True) else None)
    elif cat:
        o["CK.loss_halt"] = _halted(rv, cfg, tr, sold, held, cat, in_cat, False)

    if tr.seg in ("intraday", ""):                          # engine._intraday_entry_rule: the limit on open buys, and no re-buy after a stop that day
        icfg = ctx.cfg("intraday")
        cap = int(getattr(icfg, "intraday_max_positions", 0) or 0)
        sure, may = sum(s.cat == "intraday" for s in held), sum(_may_be(s, "intraday", tr.day) for s in held)
        o["CK.intraday_cap"] = False if cap <= 0 or sure + may < cap else True if sure >= cap else None
        stops = [] if getattr(icfg, "intraday_rebuy_after_stop", True) else [
            s for s in sold if s.ticker == tr.ticker and s.reason in ("STOP_LOSS", "TRAILING_STOP")]
        o["CK.intraday_rebuy"] = (True if any(s.mode == "intraday" for s in stops) else
                                  None if any(_may_be(s, "intraday", tr.day) for s in stops) else False)

    def returns(t):
        if t not in d["rets"]:
            x = ctx.cut(t, tr.day, 90)
            d["rets"][t] = rv.daily_returns(x["Close"]) if _recent(x, tr.day) else None
        return d["rets"][t]
    mine = returns(tr.ticker) if _stock(ctx, tr, 90) is not None else None
    if mine is not None:
        others = [s for s in held if s.ticker != tr.ticker]
        corr = {t: c for t in {s.ticker for s in others} if (r := returns(t)) is not None and (c := num(rv.correlation(mine, r))) is not None}

        def refused(names):                                 # the app's own check, on the stock of `names` most alike
            top = max((t for t in names if t in corr), key=corr.get, default=None)
            return top is not None and rv.correlation_gate_blocks(mine, {top: returns(top)}, threshold=CORR) is not None
        if corr:
            before = {s.ticker for s in others if not _same_pass(tr, s)}       # in the book before the pass, whichever pass it was
            o["CK.corr"] = max(corr.values())
            o["CK.corr_refuse"] = True if refused(before) else None if refused(corr) else False
    return o


def _ocean(ctx, st, tr, d) -> dict:
    """Ocean's own rules on the two years of bars its scan loads."""
    from trading import danger, internals
    from trading.engines import ocean
    o, df = {}, _since(_stock(ctx, tr), tr.day, YEARS2)
    if df is not None and len(df) >= 200:
        sma, rsi, vol = ocean._sma(df["Close"], 200), ocean.weekly_rsi(df["Close"]), ocean.climax_volume_ratio(df["Volume"])
        if sma:
            below = (float(df["Close"].iloc[-1]) / sma - 1) * 100
            o = {"OC.below200": below, "OC.weekly_rsi": rsi, "OC.climax": vol,
                 "OC.selected": bool(below <= -30 and rsi is not None and rsi < 25 and vol is not None and vol >= 3.0)}
        ok, why = ocean.crash_guard_stock(df, danger.evaluate_stock(df, ext=None))
        o["OC.stock_ok"], o["OC.stock_why"] = bool(ok), _words(why)
    o["OC.health"] = _health(st, tr)
    today, fresh = tr.day.date().isoformat(), internals.freshness
    with _swap(internals, freshness=lambda r, today_=None: fresh(r, today=today)):       # the app's own check asks the clock for today
        ok, why = ocean.crash_guard_market(_since(d.get("vix"), tr.day, YEAR1), d.get("damage"))
    if not why.startswith(("vix_unknown", "damage_reading")):     # a reading missing from the files is not a refusal by the market
        o["OC.market_ok"], o["OC.market_why"] = bool(ok), _words(why)
    return o


def _words(why: str) -> str:
    return next((v for k, v in RAILS.items() if why.startswith(k)), why)


def _accounts(st, ticker: str, day) -> dict:
    """{figure: {year end: value}} of the years whose accounts could be known on `day`: a year counts HEALTH_LAG days
    after its end (the app's own assumption when that is longer)."""
    from trading.engines import ocean
    from trading.valuation import snapshot
    if st["fund"] is None:
        ocean._fundamentals("")                             # loads the file once
        st["fund"] = ocean._fund_cache
    limit = pd.Timestamp(day) - pd.Timedelta(days=max(HEALTH_LAG, int(snapshot.ASSUMED["publication_lag_days"])))
    return {f: {a: v for a, v in rows.items() if pd.Timestamp(a) < limit} for f, rows in st["fund"].get(ticker.replace(".NS", ""), {}).items()}


def _health(st, tr):
    """The app's own health check on the accounts that could be known at the buy. None when the stock has no
    accounts on file or none known by then."""
    from trading import data
    from trading.engines import ocean
    sym, seen = tr.ticker.replace(".NS", ""), _accounts(st, tr.ticker, tr.day)
    keys = ("annualTotalDebt", "annualStockholdersEquity", "annualFreeCashFlow")
    if not set.intersection(*(set(seen.get(k, ())) for k in keys)):
        return None
    was = data.is_backtest_mode()
    try:
        data.set_backtest_mode(False)                       # in replay the app's check answers no without reading
        with _swap(ocean, _fund_cache={sym: seen}):
            return bool(ocean.survival_check(tr.ticker)[0])
    finally:
        data.set_backtest_mode(was)
