"""Stop and target at the buy, and every sale rule on the same buy.

Three kinds of reading, kept apart by name:
- the levels a buy gets by today's rules, from the bars before the buy (stage "Stop and target");
- outcomes: what the price did while the buy was held and after its last sale;
- sale rules: today's rules replayed day by day with the app's own check_exit, targets and danger
  alarms, and the other sale and size rules of the 12-year batch, each against today's rule in
  that batch's own replay, so that like is compared with like.
A reading that depends on the segment has one id a segment (.mom .short .swing .pos .intra); a buy
whose segment is not on file is read under each. Intraday sales need minute bars: not replayed.
A replay that has not sold by the last price has no result (None). The sold ones lean to quick losers, so a
rule is compared with today's rule by its "against" reading, where both sides are valued at the last price.
"""
from __future__ import annotations

import csv
import json
import math
import sys

import numpy as np
import pandas as pd

from . import core, ft
from .core import LABELS, F, num

ROOT = core.root() if "trading.data" in sys.modules else core.boot()
BATCH = ROOT / ft.HERE
try:
    FT, NAMES = ft.mod()[0], ft.mod()[1].NAMES
except ImportError:                                     # the folder is not in the data pack: said once, readings left out
    FT, NAMES = None, {}
from trading import danger, exit_levels, exits, scoring, targets                  # noqa: E402
from trading import decision_evidence as de                                       # noqa: E402
from trading.external_panels import StockExternals                                # noqa: E402
from trading.modes import PRESETS                                                 # noqa: E402
from trading.paper import PaperPosition                                           # noqa: E402

R4 = ("nifty200_momentum", "short", "swing", "positional")     # the segments daily bars can follow
TAG = {"nifty200_momentum": "mom", "intraday": "intra", "short": "short", "swing": "swing", "positional": "pos"}
IST = pd.Timedelta(hours=5, minutes=30)
COST = 0.0025                                           # one round trip, share of the ticket (the batch's own number)
BARS, ALARM_BARS = 320, 260                             # bars a score reads; bars the alarms read
OPEN = "still open in the replay"
ENDS = {"stop": "STOP_LOSS", "trail": "TRAILING_STOP", "target": "TAKE_PROFIT", "close": "MAX_HOLD", "open": OPEN}
HOW = {"atr": "2 x ATR", "atr_floor": "the {floor:g}% floor (2 x ATR is narrower)", "atr_cap": "the 15% cap (2 x ATR is wider)", "fixed": "fixed: no ATR"}
SIZES = ("S01", "S02")
MORE_MONEY = ("X12", "X13")                             # rules that put more money in: read here in % of the first ticket
NEUTRAL = ("catalyst", "earnings_growth", "analyst_revision", "short_interest")     # score parts that are a neutral 50 in an offline run
BUY_DAY = ("on the buy day this replay looks at the close only and the batch's replays (the yardstick X00, X01 to X16) start the next session: a stop "
           "touched and left again on the buy day itself is not seen")
NO_NAME = "with all buys in view the ones with no segment on file are counted too: pick the segment at the top of the page for its own buys only"
MAY_BE_MOM = ("with all buys in view a buy with no segment on file is counted too, but only when nothing rules Momentum out: pick Momentum at the top of the "
              "page for its own buys only")
OPEN_SAID = ("a replay not yet sold at the last price has no result, so an average is of the sold ones, which lean to quick losers "
             "(the slow winners are missing)")
OPEN_DAYS = "a replay not yet sold at the last price has no number of days, so an average is of the sold ones: the longest holds are missing"
UNFIT = "score under the sale mark before the buy"
STANDARD = "MARS's standard numbers (not the owner's stored ones, where they differ)"
RULES = {                                               # PLAN.md of the batch, written before its first run
    "X01": "stop moves to cost once the price is up 1 x ATR", "X01b": "stop moves to cost once the price is up 5%",
    "X01c": "stop moves to cost once the price is up 8%", "X02": "highest high of 22 days less 3 x ATR, in place of the trail, only once the price has been above the buy price",
    "X03": "sale at a close below the daily Supertrend(10,3), in place of the trail, only once the price has been above the buy price", "X04": "half sold half-way to the target",
    "X05": "a third sold at 1/3 and at 2/3 of the way to the target", "X06": "half sold at twice the stop distance, the rest on the trail with no target",
    "X07": "sale at session 10 when the gain is under one stop distance", "X07b": "sale at session 20 when the gain is under one stop distance",
    "X08": "stop judged on the close, with a hard stop at twice the distance", "X09": "a stop just under a level everyone sees goes 0.5% below that level",
    "X10": "no sale at the target: the stop goes to the target less 1 x ATR and the trail runs on", "X11": "at +10% lock +5%, then 5% more for each further 5%",
    "X12": "half a ticket added at +8% and at +16%", "X13": "half a ticket added once at half the stop distance, the stop moved closer",
    "X14": "sold at the close of session 5", "X15": "the trail starts only 0.5 x ATR above cost", "X16": "stop the wider of the fixed one and 2 x ATR, at most 15%",
    "S01": "ticket = the same rupees at risk (1 / stop distance), same total money", "S02": "every ticket the same, against today's size by score",
}
IN_MARS = {"X08": "; in MARS as a switch, off as shipped: Momentum only, judged at the 15:20 check",
           "X12": "; in MARS as the setting 'Pyramiding', off as shipped", "S02": "; in MARS as Sizing Mode 'fixed', not in use"}
LEFT_OUT = ("daily bars stand in for the 30-minute checks: a level touched is sold at the level, a gap at the open, stop before target on one day; "
            + BUY_DAY + "; no valuation target, rotation, drawdown step, dividend or owner sale; the sector alarm (needs that day's industry lists) is silent")


# ------------------------------------------------------------------ the list of readings
def _records() -> dict:
    """{rule: what 12 years of Momentum buys said}, from the batch's own result files. The test judged a rule that
    puts more money in for each rupee put in; its reading here is in % of the first ticket, so its record gives
    the 12-year figure in that unit too (result.csv: per_first_ticket_pct less all_pct)."""
    try:
        verdict = json.loads((BATCH / "panel" / "verdict.json").read_text())
        rows = {}
        for r in csv.DictReader(open(BATCH / "panel" / "result.csv")):
            if r["gain_pts"]:
                rows.setdefault(r["rule"], {})[r["half"]] = r
    except (OSError, ValueError, KeyError):
        return {}
    words = {"PASS": "passed, better in both halves", "worse in both halves": "worse in both halves", "one half only": "better in one half only",
             "better in both halves, not sure": "better in both halves, not surely"}
    out = {}
    for k, v in verdict.items():
        halves = [rows.get(k, {}).get(h) for h in ("first", "second")]
        if v not in words or None in halves:
            continue
        a, b = (float(r["gain_pts"]) for r in halves)
        out[k] = f"12 years of Momentum buys: {words[v]} ({a:+.2f} and {b:+.2f} points a trade before and after June 2020)."
        if k in MORE_MONEY:
            try:
                fa, fb = (float(r["per_first_ticket_pct"]) - float(r["all_pct"]) for r in halves)
            except (KeyError, ValueError):
                out[k] = f"12 years of Momentum buys, judged for each rupee put in, not in % of the first ticket as here: {words[v]} ({a:+.2f} and {b:+.2f} points)."
                continue
            out[k] = (f"12 years of Momentum buys, in % of the first ticket as here: {fa:+.2f} and {fb:+.2f} points a trade before and after June 2020, with more money in. "
                      f"The test judged each rupee put in: {words[v]} ({a:+.2f} and {b:+.2f} points).")
    return out


def _for(name: str) -> tuple:
    """The segments one of the batch's rules is for."""
    return ("short", "swing") if name == "X15" else R4[1:] if name == "X16" else R4


def _formulas() -> list:
    lv, sale = "Stop and target", "Sale rules"
    out = [F("LV.atr", "ATR: the average daily range, % of the buy price", lv, "number", "sets a level", source="trading.targets.atr")]
    for seg in core.SEGMENTS:
        t, lab, p = TAG[seg], LABELS[seg], PRESETS[seg]
        atr_stop = seg in targets.ATR_STOP_MODES
        wide = f"the wider of {-p.stop_loss_pct:.0%} and {targets.ATR_STOP_K:g} x ATR, at most {targets.ATR_STOP_CAP:.0%}"
        out += [F(f"LV.stop.{t}", f"Stop: distance below the buy price, % ({lab})", lv, "number", "sets a level", lab, source="trading.targets.stop_pct_for",
                  rule=wide if atr_stop else f"fixed {-p.stop_loss_pct:.1%}", exact="today's rule: since 5 Oct 2026" if atr_stop else "exact",
                  record="October 2026 test on 12 years: beat the fixed 5% stop in both halves (book +2.82% against +0.88%, then +21.14% against +19.33%)."
                  if atr_stop else ""),
                F(f"LV.trail.{t}", f"Trail: the fall from the highest price that sells, % ({lab})", lv, "number", "sets a level", lab,
                  rule=f"fixed {-p.trailing_stop_pct:.0%}, once the price has been above the buy price", source="trading.modes.PRESETS")]
        if seg == "intraday":
            out.append(F("LV.target.intra", "Target: distance above the buy price, % (Intraday)", lv, "number", "sets a level", lab,
                         rule="1 x ATR of 5-minute bars, kept within 1% to 6%", source="trading.targets.target_pct_for",
                         exact="approx: never known offline: it needs the 5-minute bars of the buy"))
            continue
        k, (lo, hi) = targets.ATR_TARGET_K[seg], targets.TARGET_BAND[seg]
        other = ("approx: a valuation target, where MARS had one for the stock (since 21 Oct 2026), replaces this target and is not known offline; "
                 "k x ATR since 10 Sep 2026")
        out += [F(f"LV.target.{t}", f"Target: distance above the buy price, % ({lab})", lv, "number", "sets a level", lab, source="trading.targets.target_pct_for",
                  rule=f"{k:g} x ATR, kept within {lo:.0%} to {hi:.0%}", exact=other,
                  record="August 2026 test of a flat +20% target (not of 8 x ATR, which has no test of its own): it beat +12% in all four windows "
                         "(+69.9% against +54.2% in total)." if atr_stop else ""),
                F(f"LV.rr.{t}", f"Reward against risk: target distance / stop distance ({lab})", lv, "number", "shown only", lab, good="high",
                  source="trading.targets", exact=other),
                F(f"LV.trail_need.{t}", f"Gain at which the trail takes over from the stop, % ({lab})", lv, "number", "shown only", lab,
                  source="trading.exits.trail_reach"),
                F(f"LV.trail_live.{t}", f"The trail can sell before the target is reached ({lab})", lv, "yesno", "shown only", lab, good="yes",
                  rule="more than 1 point between the gain where the trail takes over and the target", source="trading.exits.trail_reach", exact=other)]
        if atr_stop:
            out.append(F(f"LV.stop_how.{t}", f"How the stop was set ({lab})", lv, "label", "sets a level", lab, source="trading.targets.stop_pct_for",
                         exact="today's rule: since 5 Oct 2026"))
    seen = dict(source="web.trade_report.excursion (its rule, copied)", after=True,
                exact="approx: the buy day's and the sale day's own bar are left out: they do not say what came before the buy or after the sale")
    hit = {**seen, "exact": seen["exact"] + "; with no whole session between the buy and the sale only the two prices are known: yes when one of them "
                                            "is beyond the level, else empty (not known), never a no; empty too when only the bar of the buy day or the "
                                            "sale day reached the level"}
    out += [F("OUT.best", "Outcome: highest gain reached while held, %", sale, "number", "shown only", **seen),
            F("OUT.worst", "Outcome: deepest fall reached while held, %", sale, "number", "shown only", **seen),
            F("OUT.kept", "Outcome: share of the highest gain that was kept, %", sale, "number", "shown only", good="high", source=seen["source"], after=True,
              exact=seen["exact"] + "; the real result after charges over the highest gain, 0 when the buy ended at a loss"),
            F("OUT.sessions", "Outcome: sessions held", sale, "number", "shown only", source="the Trades file", after=True),
            *(F(f"OUT.after{n}", f"Outcome: the stock's move {n} sessions after the last sale, %", sale, "number", "shown only",
                source="own_trades.after_sale (its rule)", after=True) for n in (5, 10, 20)),
            F("OUT.back", "Outcome: after a sale at a loss, back over the buy price within 20 sessions", sale, "yesno", "shown only",
              source="own_trades.after_sale (its rule)", after=True, exact="exact; empty for a sale at or above the buy price")]
    for seg in R4:
        t, lab, p = TAG[seg], LABELS[seg], PRESETS[seg]
        out += [F(f"OUT.stop_hit.{t}", f"Outcome: today's stop level was touched while held ({lab})", sale, "yesno", "shown only", lab, **hit),
                F(f"OUT.target_hit.{t}", f"Outcome: today's target was touched while held ({lab})", sale, "yesno", "shown only", lab, **hit)]
        share = sum(float(scoring.weights_for(seg).get(k, 0.0) or 0.0) for k in NEUTRAL)
        blind = "" if seg == R4[0] else (f"; {share:.0%} of the {lab} score is counted as a neutral 50 (its news, earnings and analyst parts cannot be read "
                                          "offline; its short-interest part is 50 in MARS too) and its sector part is the stock alone, so a score sale "
                                          "here is uncertain")
        live = dict(stage=sale, role="sells", where=lab, after=True,
                    source="trading.exits.check_exit, trading.danger.evaluate_stock, trading.engine._danger_pass (its leash, line 4027, copied)",
                    rule=f"first to come of: stop, target, trail {-p.trailing_stop_pct:.0%}, score under {p.score_decay_exit:g}, {p.max_hold_days} calendar days held; "
                         "before them each day a danger alarm moves the stop up, two sell half",
                    exact="approx: " + LEFT_OUT + blind + "; " + (MAY_BE_MOM if seg == R4[0] else NO_NAME) + "; a buy is left empty when the score rebuilt here"
                          + ("" if seg == R4[0] else ", without news and analyst parts,") + " already stood under the sale mark before it (its first check would sell it, "
                          "which says nothing of a sale rule); a buy whose segment is not on file is replayed without the tighter "
                          "trail of a score fallen 15 points since the buy (its entry score is on no known scale)")
        out += [F(f"RP.net.{t}", f"Today's sale rules replayed: result after 0.25% charges, % ({lab})", kind="number", good="high",
                  **{**live, "exact": live["exact"] + "; " + OPEN_SAID}),
                F(f"RP.why.{t}", f"Today's sale rules replayed: how it was sold ({lab})", kind="label", pair=f"RP.net.{t}", **live),
                F(f"RP.days.{t}", f"Today's sale rules replayed: sessions held ({lab})", kind="number",
                  **{**live, "exact": live["exact"] + "; " + OPEN_DAYS}),
                F(f"RP.diff.{t}", f"Today's sale rules replayed: result less the real result, points ({lab})", kind="number", good="high",
                  **{**live, "exact": live["exact"] + "; a replay not yet sold is valued at the last price here, so it counts too: only the "
                     "buys left empty for their score are missing"}),
                F(f"RP.alarms.{t}", f"Today's sale rules replayed: days a danger alarm moved the stop or sold half ({lab})", kind="number", **live)]
    if FT is None:
        return out
    rec, src = _records(), "research.formula_batch_2026_12_24.formula_tests"
    head = "approx: the batch's daily-bar replay with " + STANDARD
    starts = "; it starts the session after the buy: a stop touched on the buy day itself is not seen; "
    for seg in R4:
        t, lab, since = TAG[seg], LABELS[seg], starts + (MAY_BE_MOM if seg == R4[0] else NO_NAME)
        base = dict(stage=sale, role="sells", where=lab, source=src + ".replay", after=True,
                    exact=head + ": no score sale, danger alarm or rotation" + since + "; " + OPEN_SAID)
        out += [F(f"X00.{t}", f"Yardstick of the other sale rules: today's rule with MARS's standard numbers, in their replay, % ({lab})", kind="number", **base),
                F(f"X00.{t}.why", f"Yardstick of the other sale rules: how it was sold ({lab})", kind="label", pair=f"X00.{t}", **base)]
    for name in (*FT.EXITS, *SIZES):
        for seg in _for(name):
            t, lab, plain = TAG[seg], LABELS[seg], NAMES.get(name, name).split(" (")[0]
            since = starts + (MAY_BE_MOM if seg == R4[0] else NO_NAME)
            more = ("; the added money counts: % of the first ticket" if name in MORE_MONEY else
                    "; in % of an average ticket, the money shared over the buys whose segment is on file" if name in SIZES else "")
            more += "; every segment is sized by the Momentum score, as the batch does" if name == "S02" else ""
            against = {"S01": "equal tickets", "S02": "today's size by score"}.get(name, "today's rule")
            alt = dict(stage=sale, kind="number", role="tested, not used" if name in IN_MARS else "not in MARS", where=lab,
                       rule=RULES[name] + IN_MARS.get(name, ""), good="high", record=rec.get(name, ""), after=True,
                       source=src + (".run_trades" if name in SIZES else ".exit_rule"))
            if name in SIZES:                                                # the sale is the same on both sides: sold replays only
                result = points = head + "; only buys whose replay was sold by the last price, which lean to quick losers" + more
                if name == "S02":
                    result += ("; this result is the yardstick's own, the same number (every replay here has equal tickets): "
                               "only its reading against the size by score says something")
            else:
                result = head + since + "; " + OPEN_SAID + more
                points = (head + ", against today's rule in the same replay" + since + "; a replay not yet sold is valued at the last price, on both sides, "
                          "so every buy counts" + more)
            out += [F(f"{name}.{t}", f"{plain}: result, % ({lab})", exact=result, **alt),
                    F(f"{name}.{t}.d", f"{plain}: against {against}, points ({lab})", exact=points, **alt)]
    return out


FORMULAS = _formulas()
OTHER = {seg: [f.id for f in FORMULAS if f.id[0] in "XS" and f.id.split(".")[1] == TAG[seg]] for seg in R4}     # the batch's readings, a segment


# ------------------------------------------------------------------ once a run
class _Run:
    """What is the same for every buy: the batch's replays, and each stock's alarms and scores day by day."""

    def __init__(self, ctx):
        self.fired, self.scores, self.other = {}, {}, {}
        self.replays, self.still, self.open_note = {}, {seg: [0, 0] for seg in R4}, None       # today's rules replayed: {(buy, segment): not yet sold}
        self.unfit, self.unfit_note = {seg: set() for seg in R4}, None                          # buys whose score already stood under the sale mark
        try:
            self.other = _other_rules(ctx) if FT else {}
        except Exception as ex:                                              # noqa: BLE001
            ctx.say(f"The other sale rules could not be replayed ({type(ex).__name__}: {ex})")
        if FT is None:
            ctx.say("The other sale rules (X01 to X16, S01, S02) are left out: research/formula_batch_2026_12_24 is not in the data pack")
        ctx.say("Sale replays, not the app's own record: " + LEFT_OUT + ". Intraday buys are not replayed (minute bars needed).")
        blind = ", ".join(f"{sum(float(scoring.weights_for(s).get(k, 0.0) or 0.0) for k in NEUTRAL):.0%} of the {LABELS[s]} score" for s in R4[1:])
        ctx.say(f"In the replay of today's sale rules a score sale of a Short, Swing or Positional buy is uncertain: {blind} is counted as a neutral 50 "
                "(news, earnings and analyst parts cannot be read offline; the short-interest part is 50 in MARS too).")
        try:
            own = _own_numbers(ctx)
        except Exception:                                                    # noqa: BLE001
            own = []
        if own:
            ctx.say("Your stored settings differ from MARS's standard numbers (" + "; ".join(own) + "). The levels (LV) and the replay of today's sale "
                    "rules (RP) use yours. The other sale rules (X01 to X16, S01, S02), their yardstick (X00) and every rule text use the standard numbers.")

    def count(self, ctx, key: str, seg: str, still_open: bool):
        """Keep one note up to date: how many replays of today's rules had not sold by the last price."""
        was = self.replays.get((key, seg))
        self.replays[key, seg] = still_open
        self.still[seg][0] += int(still_open) - int(bool(was))
        self.still[seg][1] += was is None
        left = [f"{LABELS[s]} {a} of {b}" for s, (a, b) in self.still.items() if a]
        text = ("Today's sale rules replayed: not yet sold at the last price: " + ", ".join(left) + ". These have no result of their own, so 'result after "
                "charges' is an average of the sold ones, which lean to quick losers (the slow winners are missing). 'Result less the real result' values them "
                "at the last price, so they count there.") if left else None
        self.open_note = self._keep(ctx, self.open_note, text)

    @staticmethod
    def _keep(ctx, was, text):
        """One note that grows with the run: the old wording out, the new one in."""
        if text != was:
            if was in ctx.notes:
                ctx.notes.remove(was)
            if text:
                ctx.say(text)
        return text

    def not_fit(self, ctx, key: str, seg: str):
        """A buy whose score rebuilt here stood under the segment's own sale mark before it was bought."""
        self.unfit[seg].add(key)
        text = ("Today's sale rules replayed: left empty because the score rebuilt here already stood under the segment's sale mark before the buy, so the first "
                "check would sell it, which says nothing of the rule: " + ", ".join(f"{LABELS[s]} {len(x)}" for s, x in self.unfit.items() if x) + ". The Short, Swing and Positional "
                "scores are rebuilt without their news and analyst parts, so MARS's own score of those buys may have been higher.")
        self.unfit_note = self._keep(ctx, self.unfit_note, text)

    def alarms(self, ctx, ticker: str, j: int) -> list:
        """The danger alarms on the bars before bar j: what the first check of that day reads."""
        if (ticker, j) not in self.fired:
            frame = ctx.bars[ticker].iloc[max(0, j - ALARM_BARS):j]
            self.fired[ticker, j] = danger.evaluate_stock(frame, ext=_panels(ctx, ticker, frame)) if len(frame) >= 60 else []
        return self.fired[ticker, j]

    def score(self, ctx, tr, seg: str, j: int) -> tuple:
        """(the score on the bars before bar j by the segment's own ruler, True), or (the entry score, False)
        when it cannot be read: the app then skips the score sale and the tighter trail."""
        key = (tr.ticker, seg, j)
        if key not in self.scores:
            hist = ctx.bars[tr.ticker].iloc[max(0, j - BARS):j]
            bench = ctx.cut("^NSEI", ctx.bars[tr.ticker].index[j], BARS)
            got = scoring.score_for_mode(seg, tr.ticker, hist, bench, {tr.ticker: hist}, ctx.cfg(seg), missing=None)[0] if len(hist) >= 64 else None
            self.scores[key] = num(got)
        got = self.scores[key]
        return (got, True) if got is not None else (tr.entry_score or 0.0, False)


def _own_numbers(ctx) -> list:
    """Where the owner's stored settings differ from MARS's standard numbers, in words, a segment."""
    from trading.config import Config
    std, out = Config(), []
    pct, plain = "{:.1%}".format, "{:g}".format
    for seg in core.SEGMENTS:
        cfg, p = ctx.cfg(seg), PRESETS[seg]
        pairs = (("stop", -cfg.stop_loss_pct, -p.stop_loss_pct, pct), ("trail", -cfg.trailing_stop_pct, -p.trailing_stop_pct, pct),
                 ("target without ATR", cfg.take_profit_pct, p.take_profit_pct, pct), ("score sale under", cfg.score_decay_exit, p.score_decay_exit, plain),
                 ("calendar days held at most", cfg.max_hold_days, p.max_hold_days, plain))
        diff = [f"{word} {fmt(mine)} against {fmt(theirs)}" for word, mine, theirs, fmt in pairs if abs(float(mine) - float(theirs)) > 1e-9]
        if seg in targets.ATR_STOP_MODES and bool(cfg.atr_stop_enabled) != bool(std.atr_stop_enabled):
            diff.append("ATR stop switched " + ("on" if cfg.atr_stop_enabled else "off"))
        if seg in R4 and bool(cfg.danger_layer_enabled) != bool(std.danger_layer_enabled):
            diff.append("danger alarms switched " + ("on" if cfg.danger_layer_enabled else "off"))
        if seg in R4 and getattr(cfg, "stop_on_close_enabled", False) and seg in tuple(getattr(cfg, "stop_on_close_modes", ()) or ()):
            diff.append("the stop judged on the day's close is switched on (NOT followed here: every replay of today's rules still sells when the stop is "
                        "touched during the day)")
        if seg in R4 and getattr(cfg, "pyramid_enabled", False):
            diff.append("Pyramiding is switched on (NOT followed here: no replay of today's rules adds to a holding)")
        if diff:
            out.append(f"{LABELS[seg]}: " + ", ".join(diff))
    return out


def prepare(ctx):
    ctx.extra["sale"] = _Run(ctx)
    return ctx.extra["sale"]


def _segs(tr) -> tuple:
    """The segments this buy's sale is replayed under."""
    return (tr.seg,) if tr.seg in R4 else () if tr.seg == "intraday" else R4[:1] if tr.seg == "ocean" else R4[1:] if tr.not_mom else R4


def _panels(ctx, ticker: str, frame):
    """What the two panel-fed alarms read. The index alarm gets Nifty's closes of the stock's own last 21
    sessions; the sector alarm needs that day's verified industry lists, which no file holds: it stays silent."""
    sx = StockExternals(ticker=ticker)
    index = ctx.cut("^NSEI", frame.index[-1] + pd.Timedelta(days=1), 21)
    if index is not None and len(index) == 21 and index.index.equals(frame.index[-21:]):
        sx.index_close = index.Close.to_numpy(float)
    return sx


def _other_rules(ctx) -> dict:
    """The batch's program on every buy and segment: {(buy, its price, segment): {id: value}}."""
    pairs = [(tr, seg) for tr in ctx.trades for seg in _segs(tr)]
    if not pairs:
        return {}
    ft.table(ctx)                                                           # builds each stock once for every family that reads the batch
    stocks = ctx.extra["ft_stocks"]
    rows = pd.DataFrame([dict(ticker=tr.ticker, seg=seg, day=tr.day, px=tr.px, ticket=tr.ticket, actual=tr.actual) for tr, seg in pairs])
    d = FT.run_trades(stocks, rows, None, at_close=False)
    if not len(d):
        return {}
    row = {(r.ticker, r.seg, r.day, r.px): r for r in d.itertuples()}
    on_file = {(tr.ticker, seg, tr.day, float(tr.px)) for tr, seg in pairs if tr.seg in R4}
    done = d[d.why != "open"]
    told = done[[k in on_file for k in zip(done.ticker, done.seg, done.day, done.px)]]
    ref = told if len(told) else done                                       # the buys the size rules share their money over
    risk, slab = (1 / ref.stop).mean(), ref.slab.mean()
    out, still = {}, {seg: [0, 0] for seg in R4}
    for tr, seg in pairs:
        r = row.get((tr.ticker, seg, tr.day, float(tr.px)))
        if r is None:
            continue
        s, t = stocks[tr.ticker], TAG[seg]
        e = s.at(tr.day)
        still[seg][0], still[seg][1] = still[seg][0] + (r.why == "open"), still[seg][1] + 1
        so_far = 100 * float(r.base)                                         # today's rule; at the last price when it has not sold
        lev, base = FT.levels(s, e - 1, r.px, seg), None if r.why == "open" else so_far
        got = {f"X00.{t}": base, f"X00.{t}.why": ENDS[r.why]}
        for name in FT.EXITS:
            rule = FT.exit_rule(name, s, e - 1, r.px, seg, lev)
            if rule is None:
                continue
            levels, x = rule
            if x.pop("trail_off", False):
                x["arm"] = math.inf
            val, why, _, put = FT.replay(s, e, r.px, seg, levels, x)
            val = 100 * val * put                                            # in % of the first ticket; at the last price when not yet sold
            got[f"{name}.{t}"], got[f"{name}.{t}.d"] = None if why == "open" else val, val - so_far
        if base is not None and len(ref):
            equal_risk, by_score = base / r.stop / risk, base * r.slab / slab
            got.update({f"S01.{t}": equal_risk, f"S01.{t}.d": equal_risk - base, f"S02.{t}": base, f"S02.{t}.d": base - by_score})
        out[tr.key, tr.px, seg] = {k: round(float(v), 3) if isinstance(v, float) else v for k, v in got.items()}
    left = [f"{LABELS[seg]} {a} of {b}" for seg, (a, b) in still.items() if a]
    if left:
        ctx.say("The other sale rules, replayed to the last price: today's rule had not yet sold " + ", ".join(left) + " buys. Those have no result, so an "
                "average of results is of the sold ones, which lean to quick losers, and a rule that sells early looks better than it is. Compare a rule "
                "with today's rule by its 'against' reading: there both sides are valued at the last price when not yet sold, and every buy counts.")
    return out


# ------------------------------------------------------------------ one buy
def _position(ctx, tr, seg: str, hist) -> PaperPosition:
    """The holding as the app opens it: stop and target set from the bars before the buy."""
    cfg = ctx.cfg(seg)
    stop, _ = targets.stop_price_for(seg, tr.px, hist, cfg.stop_loss_pct, enabled=bool(cfg.atr_stop_enabled))
    target, _ = targets.target_price_for(seg, tr.px, hist, cfg.take_profit_pct)
    tags = [x for x in tr.tags.split(",") if x] + (["ocean"] if tr.seg == "ocean" and "ocean" not in tr.tags else [])
    return PaperPosition(ticker=tr.ticker, qty=max(1, int(tr.qty)), entry_price=tr.px, entry_date=(tr.when - IST).to_pydatetime(), sector="", peak_price=tr.px,
                         entry_score=tr.entry_score or 0.0, reasoning="", mode=seg, stop_price=stop, target_price=target, tags=tags)


def _levels(ctx, tr) -> dict:
    hist = ctx.cut(tr.ticker, tr.day, 60)                                   # the ATR reads the last 15 bars
    a = targets.atr(hist)
    out = {"LV.atr": None if a is None else round(100 * a / tr.px, 3)}
    for seg in ctx.segs_for(tr):
        cfg, t = ctx.cfg(seg), TAG[seg]
        stop, how = targets.stop_pct_for(seg, tr.px, hist, cfg.stop_loss_pct, enabled=bool(cfg.atr_stop_enabled))
        out[f"LV.stop.{t}"], out[f"LV.trail.{t}"] = round(-100 * stop, 3), round(-100 * cfg.trailing_stop_pct, 3)
        if seg == "intraday":
            out["LV.target.intra"] = None
            continue
        target, _ = targets.target_pct_for(seg, tr.px, hist, cfg.take_profit_pct)
        reach = exits.trail_reach(_position(ctx, tr, seg, hist), cfg)
        out.update({f"LV.target.{t}": round(100 * target, 3), f"LV.rr.{t}": round(target / -stop, 3),
                    f"LV.trail_need.{t}": reach["need_pct"], f"LV.trail_live.{t}": reach["live"]})
        if seg in targets.ATR_STOP_MODES:
            out[f"LV.stop_how.{t}"] = HOW.get(how["source"], how["source"]).format(floor=round(100 * abs(cfg.stop_loss_pct), 4)) if how.get("reason") in (None, "no_atr") else "fixed: the ATR stop is switched off"
    return out


def _outcome(ctx, tr, levels: dict) -> dict:
    """What the bars say happened between the buy and the last sale, and after it."""
    names = ("OUT.best", "OUT.worst", "OUT.kept", "OUT.sessions", "OUT.after5", "OUT.after10", "OUT.after20", "OUT.back")
    out = {**dict.fromkeys(names), **{f"OUT.{k}.{TAG[s]}": None for s in _segs(tr) for k in ("stop_hit", "target_hit")}}
    df, sold = ctx.bars[tr.ticker], tr.out.normalize()
    i, j = int(df.index.searchsorted(tr.day)), int(df.index.searchsorted(sold))
    bar = df.iloc[j] if j < len(df) and df.index[j] == sold else None
    px = None if bar is None else core.on_basis(tr.out_px, bar.Low, bar.High, bar.Close)
    if px is None:
        ctx.say("Some sales fit no price bar of their day (a holiday, or a price off the day's range): their outcome readings are empty")
        return out
    out["OUT.sessions"] = j - i
    c = df.Close.to_numpy()
    out.update({f"OUT.after{n}": round(100 * (c[j + n] / px - 1), 3) for n in (5, 10, 20) if j + n < len(c)})
    if j + 20 < len(c) and px < tr.px:                                      # after a sale above the buy price a "back over it" says nothing
        out["OUT.back"] = bool(c[j + 1:j + 21].max() > tr.px)
    if j > i:                                                              # a same-day sale has no bar that is all its own
        best = max(tr.px, px, *df.High.to_numpy()[i + 1:j]) / tr.px - 1
        worst = min(tr.px, px, *df.Low.to_numpy()[i + 1:j]) / tr.px - 1
        out.update({"OUT.best": round(100 * best, 3), "OUT.worst": round(100 * worst, 3),
                    "OUT.kept": round(100 * min(1.0, max(0.0, tr.actual / best)), 1) if best > 0 else None})
        for seg in _segs(tr):
            t = TAG[seg]
            stop, target = levels.get(f"LV.stop.{t}"), levels.get(f"LV.target.{t}")
            if stop is not None and target is not None:                    # not touched by the whole sessions and the two prices: a no only when there is
                low, high = (100 * (f(x.iloc[i], x.iloc[j]) / tr.px - 1) for f, x in ((min, df.Low), (max, df.High)))       # a whole session between and
                for name, touched, edge in (("stop_hit", 100 * worst <= -stop, low <= -stop), ("target_hit", 100 * best >= target, high >= target)):
                    out[f"OUT.{name}.{t}"] = True if touched else False if j - i > 1 and not edge else None                 # neither edge bar reached it
    return out


def _replay(ctx, run, tr, seg: str) -> tuple:
    """Today's sale rules on one buy read as one segment: (result % or None, how it ended, sessions or None, alarm days,
    its worth: the result, or for a replay not yet sold its value at the last price, half sales already made counted).

    A day at a time, in the order the app works: the danger alarms on the bars to the day before, at the first
    price of the day; then check_exit at the open, the low, the high and the close (the low before the high:
    which came first is not known), with the score of the bars to the day before. On the buy day only the
    close is known to come after the buy, and an alarm acts at about the buy price."""
    df, cfg = ctx.bars[tr.ticker], ctx.cfg(seg)
    e = int(df.index.searchsorted(tr.day))
    pos = _position(ctx, tr, seg, ctx.cut(tr.ticker, tr.day, 60))
    leash = max(abs(danger.TIGHTEN_PCT), abs(cfg.stop_loss_pct), (tr.px - pos.stop_price) / tr.px)     # never closer than the stop accepted at the buy
    told = {"entry_score_comparable": tr.entry_score is not None and tr.seg == seg}    # a segment not on file: the entry score is on no known scale
    o, h, l, c = (df[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
    whole, back, acted = pos.qty, 0.0, 0
    late = tr.when.hour * 60 + tr.when.minute >= 15 * 60 + 30               # bought after the close: that day has no check
    score, told["score_available"] = run.score(ctx, tr, seg, e)              # the app's own check at the buy price itself: only the score can sell there
    with de.capture(dict(told)):
        if exits.check_exit(_position(ctx, tr, seg, ctx.cut(tr.ticker, tr.day, 60)), tr.px, score, cfg, tr.day.to_pydatetime().replace(hour=4)) == (True, "SCORE_DECAY"):
            return None, UNFIT, None, None, None
    for j in range(e + late, len(df)):
        buy_day = j == e
        first = tr.px if buy_day else o[j]
        plan = danger.plan(tr.ticker, run.alarms(ctx, tr.ticker, j) if cfg.danger_layer_enabled else [], True).action
        if plan == "TIGHTEN" and round(first * (1 - leash), 2) > pos.stop_price:
            pos.stop_price, acted = round(first * (1 - leash), 2), acted + 1
        elif plan == "EXIT_HALF":
            half, acted = pos.qty // 2 or pos.qty, acted + 1                # the last share goes whole
            back, pos.qty = back + half * first, pos.qty - half
            if not pos.qty:
                net = round(100 * (back / (whole * tr.px) - 1 - COST), 3)
                return net, "DANGER_EXIT_HALF", j - e, acted, net
        score, told["score_available"] = run.score(ctx, tr, seg, j)
        now = df.index[j].to_pydatetime().replace(hour=4)                   # a check in the session, on the app's clock
        for kind, price in (("close", c[j]),) if buy_day else (("open", o[j]), ("low", l[j]), ("high", h[j]), ("close", c[j])):
            trail = exit_levels.trail_level(pos, price, score, cfg, **told)     # where the trail sells, before this check moves the highest price
            with de.capture(dict(told)):
                sold, why = exits.check_exit(pos, price, score, cfg, now)
            if not sold:
                continue
            if kind != "open" and why == "TAKE_PROFIT":                     # a level crossed inside the day is sold at the level, a gap at the open
                price = pos.target_price
            elif kind != "open" and why in ("STOP_LOSS", "TRAILING_STOP"):  # on the way down the higher level is reached first
                price, why = (trail, "TRAILING_STOP") if trail and (why == "TRAILING_STOP" or trail > pos.stop_price) else (pos.stop_price, "STOP_LOSS")
            net = round(100 * ((back + pos.qty * price) / (whole * tr.px) - 1 - COST), 3)
            return net, why, j - e, acted, net
    return None, OPEN, None, acted, round(100 * ((back + pos.qty * float(c[-1])) / (whole * tr.px) - 1 - COST), 3)


def compute(ctx, tr) -> dict:
    run = ctx.extra.get("sale") or prepare(ctx)
    out, levels = {}, {}
    try:
        levels = _levels(ctx, tr)
    except Exception as ex:                                                  # noqa: BLE001
        ctx.say(f"Stop and target could not be read for some buys ({type(ex).__name__})")
    out.update(levels)
    try:
        out.update(_outcome(ctx, tr, levels))
    except Exception as ex:                                                  # noqa: BLE001
        ctx.say(f"The outcome of some buys could not be read ({type(ex).__name__})")
    kept = dict(scoring._SCORING_CONTEXT)                                    # another family's market readings of the day
    scoring.set_scoring_context()                                            # what the last scan left for a past day is not known: none
    try:
        for seg in _segs(tr):
            t = TAG[seg]
            try:
                net, why, days, acted, worth = _replay(ctx, run, tr, seg)
            except Exception as ex:                                          # noqa: BLE001
                ctx.say(f"Today's sale rules could not be replayed on some buys ({type(ex).__name__})")
                net = why = days = acted = worth = None
            if why == UNFIT:
                run.not_fit(ctx, tr.key, seg)
                why = None
            if why is not None:
                run.count(ctx, tr.key, seg, why == OPEN)
            out.update({f"RP.net.{t}": net, f"RP.why.{t}": why, f"RP.days.{t}": days, f"RP.alarms.{t}": acted,
                        f"RP.diff.{t}": None if worth is None else round(worth - 100 * tr.actual, 3)})
            out.update({**dict.fromkeys(OTHER[seg]), **run.other.get((tr.key, tr.px, seg), {})})
    finally:
        scoring.set_scoring_context(**kept)
    return {k: float(v) if isinstance(v, np.floating) else v for k, v in out.items()}
