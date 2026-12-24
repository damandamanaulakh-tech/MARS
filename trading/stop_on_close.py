"""The stop judged on the day's close (MARS Upgrade Table row U18; Shipment
set 2, part 8), behind a switch that starts OFF.

Owner, 24 Dec 2026: "build part 8 switched off and ship it with set 2". The
question he answered: "Shall I build it as a switch that starts off, for
Momentum only? A stock would be sold when it CLOSES under its stop; in the day
only at twice the distance."

THE RULE, while `cfg.stop_on_close_enabled` is on, for a holding whose segment
is in `cfg.stop_on_close_modes` (Momentum; an Ocean dip buy is its own segment
and is left out, as the test had none):
- in the day a price at or under the stop does NOT sell;
- a HARD stop one more buy-time stop distance below the stop sells at once.
  For a stop still where the buy put it that is twice the distance below the
  buy price, the tested level. A stop moved since (the danger layer raises it,
  a cash dividend lowers it) keeps the same extra distance below itself;
- from 15:15 IST any in-session check judges the stop on its own price: at or
  under the stop = sold. The 15:20 check is the day's last that can sell;
- a day whose official close ends at or under the stop without a sale is sold
  at the next in-session check by the rule that already exists (row S5,
  STOP_OVERDUE in trading/stop_watch.py). That rule is not changed here and is
  what catches a missed 15:20 check. When row S5 could NOT judge that close for
  a holding that was in the book (no price bar for that session, or no record
  of the stop then), the stop acts as before for that check (`close_unjudged`);
- everything else acts in the day exactly as before: target, trailing stop,
  score floor, holding limit, the valuation exit, and the danger layer (its
  tighter stop is judged like any stop; its half sale on two alarms still
  sells half in the day).

EVIDENCE (the 12-year test of 24 Dec 2026, rule X08; its files are named in
docs/repairs/releases/2026-12-24-stop-on-close-switch.md): 11,043 finished
trades of 11,055 Momentum buys of 191 stocks, 2015 to 2026, +0.43 and +0.38
points a trade before and after July 2020; on the whole Rs 5 crore book about
+4.0 and +3.8 points of return in total over each half's three test periods,
with no period's deepest fall more than 2 points worse. One pass in 41 tried
rules; it was worse in two of the three losing periods. The test sold at the
day's own close and knew no danger layer; the app sells at the 15:20 check's
price or the next morning. So the switch starts OFF and the owner owns it.

WHY A COPY OF THE HOLDING. trading/exits.py is a SEALED input of three frozen
studies (its bytes are hashed), and check_exit returns at the stop BEFORE it
looks at the target, the trail, the score or the holding limit. So the engine
cannot skip the stop inside it, nor ignore its answer. In the day the engine
hands check_exit a shallow COPY of the holding whose stop is the hard stop:
check_exit then sells at the hard stop and otherwise goes on to every other
rule, untouched. The real holding's stop is never changed; only the highest
price check_exit noted on the copy is written back (`sync`).

Nothing here sells, journals, or reads a clock: the engine does (refresh and
the early stop check), and the Positions page reads the same view.
"""
from __future__ import annotations

import copy
from datetime import datetime, time, timezone
from typing import Optional

from . import stop_watch as sw
from .category_budget import category_of
from .stop_watch import stop_level

# From this IST minute a check judges the stop on its own price. The 15:20
# check is the day's last that can sell; 15:15 leaves room for a check that a
# 15-minute setting places there. Not a knob: it names the app's own clock.
CLOSE_CHECK_FROM = time(15, 15)
SESSION_END = time(15, 30)
# The tested rule (X08): hard stop at twice the buy-time stop distance.
HARD_STOP_MULTIPLE = 2.0

IN_DAY, CLOSE_CHECK, PLAIN, OUT_OF_SESSION = "in_day", "close_check", "plain_stop", "out_of_session"
# Why a covered holding's stop acts as before on a check (rule PLAIN).
NO_HARD_STOP, LAST_CLOSE_NOT_JUDGED = "no_hard_stop", "last_close_not_judged"
LAST_CLOSE_UNDER_STOP = "last_close_under_stop"
# The four things that leave a last close unjudged, for the screens and records.
NOT_JUDGED_CAUSES = ("no price bar for that day, a split or bonus not yet applied, no record of "
                     "its stop then, or a failed read")


def enabled(cfg) -> bool:
    return bool(getattr(cfg, "stop_on_close_enabled", False))


def modes(cfg) -> tuple:
    """The segments the rule covers. A stored string (a hand-edited setting)
    is one segment's name, never read letter by letter."""
    value = getattr(cfg, "stop_on_close_modes", ()) or ()
    if isinstance(value, str):
        value = (value,)
    try:
        return tuple(str(m) for m in value)
    except TypeError:
        return ()


def applies(position, cfg) -> bool:
    """The switch is on, exits are on, and this holding's segment is covered.
    The segment is the one the book counts it under (an "ocean" tag = Ocean,
    whatever its mode; a blank mode = Momentum)."""
    if not enabled(cfg) or getattr(cfg, "disable_exits", False):
        return False
    return category_of(position) in modes(cfg)


def width(position, cfg, entry_width=None) -> Optional[float]:
    """The stop distance the holding got at its buy, as a fraction of the buy
    price: the engine's reading of the holding's own record (`entry_width`),
    else the segment's stop percentage. None when neither is a usable number."""
    try:
        w = float(entry_width or 0.0)
    except (TypeError, ValueError):
        w = 0.0
    if not 0.0 < w < 1.0:
        try:
            w = abs(float(getattr(cfg, "stop_loss_pct", 0.0) or 0.0))
        except (TypeError, ValueError):
            w = 0.0
    return w if 0.0 < w < 1.0 else None


def hard_stop(position, cfg, entry_width=None) -> Optional[float]:
    """The price that sells at once in the day: the stop check_exit uses now,
    less one more buy-time stop distance (in rupees of the buy price). None
    when there is no stop, no distance, or the level would not be a price."""
    stop = stop_level(position, cfg)
    w = width(position, cfg, entry_width)
    try:
        entry = float(getattr(position, "entry_price", 0.0) or 0.0)
    except (TypeError, ValueError):
        entry = 0.0
    if stop is None or stop <= 0 or w is None or entry <= 0:
        return None
    hard = round(stop - (HARD_STOP_MULTIPLE - 1.0) * w * entry, 2)
    return hard if 0 < hard < stop else None


def is_close_check(ist_now) -> bool:
    """Is this IST clock inside the day's close check (15:15 to 15:30)? The
    caller also asks whether a sale can be booked now."""
    try:
        t = ist_now.time()
    except AttributeError:
        return False
    return CLOSE_CHECK_FROM <= t < SESSION_END


def close_unjudged(position, frame, now, cfg, is_trading_day=None) -> bool:
    """Row S5 judges the last completed session's close against the stop then
    and now. True when it could NOT for a holding that was in the book at that
    close: the daily frame has no bar dated that session, or the record cannot
    say what the stop was then. A holding entered after that close has nothing
    to judge (False). `now` is the caller's clock (UTC)."""
    day = sw.judged_session(now, is_trading_day)
    close_at = datetime.combine(day, sw.CLOSE_TIME, sw.IST).astimezone(timezone.utc)
    entered = sw.entered_at(position)
    if entered is not None and close_at <= entered:
        return False
    if sw.session_close(frame, day) is None:
        return True
    return sw.stop_at(position, close_at, cfg) is None


def view(position, cfg, *, close_check: bool, entry_width=None, in_session: bool = True,
         plain_why: Optional[str] = None):
    """(the holding to hand to check_exit and exit_levels.stop_hit, info).

    - rule not applying: (the holding itself, None). Nothing changes.
    - `plain_why` given (the last close was at or under the stop, or could
      not be judged): (the holding itself, info "plain_stop"): the stop acts
      at this check as before.
    - in the close check: (the holding itself, info "close_check"): the stop
      is judged on this price, as it always was.
    - the hard stop cannot be worked out: (the holding itself, info
      "plain_stop"): the stop acts in the day as before, and the record says so.
    - otherwise a COPY whose stop is the hard stop: info "in_day" in the
      session, "out_of_session" when no sale can be booked now (the day's
      close then decides, by row S5, at the next in-session check).
    """
    if not applies(position, cfg):
        return position, None
    stop = stop_level(position, cfg)
    w = width(position, cfg, entry_width)
    hard = hard_stop(position, cfg, entry_width)
    info = {"stop": round(stop, 2) if stop else None, "hard_stop": hard,
            "width_pct": round(w * 100, 2) if w else None,
            "close_check_from": CLOSE_CHECK_FROM.strftime("%H:%M"),
            # this check can sell and its clock is inside 15:15 to 15:30
            "in_close_check": bool(close_check)}
    if plain_why:
        return position, {**info, "rule": PLAIN, "why": plain_why}
    if close_check:
        return position, {**info, "rule": CLOSE_CHECK}
    if hard is None:
        return position, {**info, "rule": PLAIN, "why": NO_HARD_STOP}
    seen = copy.copy(position)
    seen.stop_price = hard
    return seen, {**info, "rule": IN_DAY if in_session else OUT_OF_SESSION}


def sync(position, seen) -> None:
    """check_exit notes the highest price on the object it was handed. Write it
    back to the real holding when that object was the in-day copy (for the
    holding itself this compares a number with itself and changes nothing)."""
    try:
        peak = float(getattr(seen, "peak_price", 0.0) or 0.0)
        if peak > float(getattr(position, "peak_price", 0.0) or 0.0):
            position.peak_price = peak
    except (TypeError, ValueError):
        pass


def under_stop(info, price) -> bool:
    """At or under the stop and above the hard stop while the stop is not the
    level that sells (in the day, or with the market closed)."""
    if not info or info.get("rule") not in (IN_DAY, OUT_OF_SESSION):
        return False
    try:
        return info["hard_stop"] < float(price) <= info["stop"]
    except (TypeError, ValueError, KeyError):
        return False


def waits(info, price) -> bool:
    """In the session, under the stop, above the hard stop: the holding is not
    sold now and waits for the close check."""
    return bool(info) and info.get("rule") == IN_DAY and under_stop(info, price)


def words(info) -> str:
    """One plain sentence for the journal and the screens."""
    if not info:
        return ""
    stop, hard, rule = info.get("stop"), info.get("hard_stop"), info.get("rule")
    if rule == CLOSE_CHECK:
        return (f"Stop judged on the close is on: this check (from {info['close_check_from']} IST) "
                f"judges the stop ₹{stop:,.2f} on its own price.")
    if rule == PLAIN and info.get("why") == LAST_CLOSE_UNDER_STOP:
        return ("Stop judged on the close is on: the last session closed at or under this "
                "holding's stop of that day, so the close has decided and it is due for sale at "
                "this check.")
    if rule == PLAIN and info.get("why") == LAST_CLOSE_NOT_JUDGED:
        return (f"Stop judged on the close is on, but the last session's close could not be judged "
                f"for this holding ({NOT_JUDGED_CAUSES}), so its stop acts at this check as before.")
    if rule == PLAIN:
        return ("Stop judged on the close is on, but this holding's hard stop cannot be worked "
                "out, so its stop acts in the day as before.")
    if rule == OUT_OF_SESSION:
        return (f"Stop judged on the close is on and the market is closed: if the last session's "
                f"official close was at or under the stop ₹{stop:,.2f}, it is sold at the first "
                f"in-session check (if that close cannot be read, its stop acts at that check as "
                f"before); otherwise the stop is judged at the next 15:20 check. The hard stop "
                f"₹{hard:,.2f} sells at any in-session check.")
    return (f"Stop judged on the close is on: the stop ₹{stop:,.2f} is judged at the 15:20 check "
            f"(any check from {info['close_check_from']} IST), not in the day. Of its two stops only "
            f"the hard stop ₹{hard:,.2f} sells in the day; the trailing stop, target, score floor, "
            f"holding limit and danger checks still act.")
