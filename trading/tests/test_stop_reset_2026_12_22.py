"""Row S53 (owner 22 Dec 2026: "Add a reset row"): the rule of the one-time
stop reset (trading/stop_reset.py). Every case runs the real rule on a real
holding; the last test checks the replay against a simulation of the old and
the fixed danger code on random price paths."""
import random
from datetime import datetime, timedelta

from trading import stop_reset as sr
from trading.paper import PaperPosition

BUY = datetime(2026, 12, 1, 4, 0, 0)


def _pos(**kw):
    base = dict(ticker="AAA.NS", qty=100, entry_price=100.0, entry_date=BUY, sector="IT",
                peak_price=100.0, entry_score=70.0, reasoning="MOM + QUALITY", mode="swing",
                stop_price=114.0, target_price=140.0, custom_levels=True)
    base.update(kw)
    pos = PaperPosition(**base)
    pos.trade_evidence = {"entry": {"at": "2026-12-01T04:00:00+00:00",
                                    "fill": {"price": 100.0, "stop": 88.0}}, "amendments": []}
    return pos


def _t(day, price, pct, new_stop, ticker="AAA.NS"):
    return {"ts": (BUY + timedelta(days=day)).isoformat(), "ticker": ticker, "action": "DANGER_TIGHTEN",
            "price": price, "leash_pct": pct, "new_stop": new_stop, "why": "x"}


def _a(day, price, pct, why="2 tripwires (existing stop already tighter)", ticker="AAA.NS"):
    return {"ts": (BUY + timedelta(days=day)).isoformat(), "ticker": ticker, "action": "DANGER_ALERT",
            "price": price, "leash_pct": pct, "why": why}


# entry 100, entry stop 88 (12% wide). Tighten 1 at 110 with the 12% leash -> 96.80.
# Tighten 2 at 120: the old code read width 0 off the raised stop -> 5% leash -> 114.00.
OLD = [_t(4, 110.0, 12.0, 96.8), _t(9, 120.0, 5.0, 114.0)]


def test_a_stop_narrowed_by_the_old_code_goes_back_to_the_entry_width_leash():
    out = sr.plan(_pos(), OLD, 0.12, "entry_record")
    assert out["status"] == "reset"
    assert out["old_stop"] == 114.0 and out["new_stop"] == 105.6      # 120 x (1 - 12%)
    assert out["tightens"] == 2 and out["entry_width_pct"] == 12.0


def test_a_holding_whose_tightens_all_kept_the_entry_width_is_not_touched():
    lines = [_t(4, 110.0, 12.0, 96.8), _t(9, 120.0, 12.0, 105.6)]
    out = sr.plan(_pos(stop_price=105.6), lines, 0.12, "entry_record")
    assert out == {"status": "unaffected", "ticker": "AAA.NS", "stop": 105.6}


def test_a_leash_recorded_to_two_decimals_is_not_read_as_narrower():
    # width 12.3456%: the line says 12.35 and its stop is exact to the paisa
    w = 0.123456
    first = round(2950.0 * (1 - w), 2)
    lines = [_t(4, 2950.0, 12.35, first)]
    pos = _pos(entry_price=2800.0, stop_price=first)
    pos.trade_evidence["entry"]["fill"] = {"price": 2800.0, "stop": round(2800.0 * (1 - w), 2)}
    assert sr.plan(pos, lines, w, "entry_record") == {"status": "unaffected", "ticker": "AAA.NS", "stop": first}


def test_a_cheap_share_on_an_owner_ticket_note_is_not_listed_on_paisa_rounding():
    """Second review: buy 39.65, ticket stop -10% -> the ticket set 35.69 (really
    9.987% wide); the first tighten at 39.80 used that width -> 35.83. The note
    says 10%: without room for the ticket stop's own rounding the holding was
    listed 'entry width does not match its first tighten'."""
    pos = _pos(entry_price=39.65, stop_price=35.83, reasoning="OWNER BUY. Custom levels: stop -10% (Rs 35.69)")
    pos.trade_evidence["entry"]["fill"] = {"price": 39.65, "stop": 37.67}
    lines = [_t(4, 39.80, 9.99, 35.83)]
    assert sr.plan(pos, lines, 0.10, "owner_ticket_note") == {"status": "unaffected", "ticker": "AAA.NS", "stop": 35.83}
    # the same line against a width from the fill record gets no such room
    assert sr.plan(pos, lines, 0.10, "entry_record")["reason"] == "entry_width_disagrees_with_first_tighten"


def test_never_tightened_and_intraday_holdings_are_skipped():
    assert sr.plan(_pos(custom_levels=False), OLD, 0.12, "entry_record")["status"] == "skip"
    assert sr.plan(_pos(mode="intraday"), OLD, 0.12, "entry_record")["status"] == "skip"


def test_an_owner_ticket_stop_is_skipped_and_an_unexplained_one_is_listed():
    owner = _pos(reasoning="OWNER BUY. Custom levels: stop -10% (Rs 90)")
    assert sr.plan(owner, [], 0.10, "owner_ticket_note") == {
        "status": "skip", "ticker": "AAA.NS", "reason": "owner_levels"}
    out = sr.plan(_pos(), [], 0.12, "entry_record")
    assert out["status"] == "listed" and out["reason"] == "stop_moved_no_danger_line_on_record"


def test_anything_else_that_moved_the_stop_or_the_buy_price_is_listed_not_replayed():
    cases = [
        (dict(ca_applied=["AAA|2026-12-08|split"]), "split_or_bonus_on_record"),
        (dict(dividends_applied=[{"key": "k", "amount": 2.0}]), "dividend_on_record"),
        (dict(pyramid_adds=1), "pyramid_add_on_record"),
        (dict(entry_price=98.5), "buy_price_changed_since_entry"),
        (dict(stop_price=0.0), "no_entry_price_or_stop"),
    ]
    for kw, reason in cases:
        out = sr.plan(_pos(**kw), OLD, 0.12, "entry_record")
        assert (out["status"], out["reason"]) == ("listed", reason), kw


def test_a_width_that_is_not_a_record_of_the_entry_is_listed():
    for width, source in ((0.12, "current_stop"), (0.12, "first_recorded_move"), (0.12, "unknown"),
                          (0.0, "entry_record"), (1.2, "entry_record"), (float("nan"), "entry_record"),
                          (None, "entry_record")):
        out = sr.plan(_pos(), OLD, width, source)
        assert (out["status"], out["reason"]) == ("listed", "entry_width_not_on_record"), (width, source)
    for source in sr.TRUSTED_WIDTH_SOURCES:
        assert sr.plan(_pos(), OLD, 0.12, source)["status"] == "reset"


def test_a_record_that_does_not_reproduce_todays_stop_is_listed():
    cases = [
        (_pos(stop_price=115.0), OLD, "record_does_not_reproduce_the_stop"),       # something else moved it
        (_pos(), [OLD[0]], "record_does_not_reproduce_the_stop"),                  # a tighten line is missing
        (_pos(), [_t(4, 110.0, 12.0, 96.8), _t(9, 120.0, 5.0, 113.0)], "tighten_line_inconsistent"),
        (_pos(), [_t(4, 110.0, 12.0, 96.8), _t(9, 120.0, None, 114.0)], "tighten_line_unreadable"),
        (_pos(), [_t(4, 110.0, 12.0, 96.8), _t(9, float("nan"), 5.0, 114.0)], "tighten_line_unreadable"),
        # a later "tighten" below the stop before it: the danger layer never lowers a stop
        (_pos(stop_price=92.4), [_t(4, 110.0, 12.0, 96.8), _t(9, 105.0, 12.0, 92.4)], "tighten_lines_out_of_order"),
        # the first tighten already used 5%: the holding's stop was not 12% wide then
        (_pos(stop_price=104.5), [_t(4, 110.0, 5.0, 104.5)], "entry_width_disagrees_with_first_tighten"),
    ]
    for pos, lines, reason in cases:
        out = sr.plan(pos, lines, 0.12, "entry_record")
        assert (out["status"], out["reason"]) == ("listed", reason), reason


def test_an_already_tighter_alert_counts_in_the_replay_and_an_alert_week_line_does_not():
    # after tighten 2 the category stop was widened to 11%: at 128 the old code
    # found its stop already tighter (128 x 0.89 = 113.92 <= 114); the fixed
    # code, holding 105.60, would have tightened to 128 x 0.88 = 112.64
    lines = OLD + [_a(12, 128.0, 11.0)]
    assert sr.plan(_pos(), lines, 0.12, "entry_record")["new_stop"] == 112.64
    week = OLD + [_a(12, 128.0, 11.0, why="1 tripwire fired (alert only this week)")]
    assert sr.plan(_pos(), week, 0.12, "entry_record")["new_stop"] == 105.6
    bad = OLD + [_a(12, None, 11.0)]
    assert sr.plan(_pos(), bad, 0.12, "entry_record")["reason"] == "alert_line_unreadable"


def test_a_missing_middle_tighten_is_caught_by_the_chain_of_leashes():
    """First review: T1 104 (12%) -> 91.52; T2 108 with the width read off the
    moved stop (8.48%) -> 98.84; T3 105 at the 5% floor -> 99.75. Without T2
    the two lines left still rise and end on today's stop, and the replay
    would land at 92.40 instead of 95.04 (108 x 0.88)."""
    t1, t2, t3 = _t(3, 104.0, 12.0, 91.52), _t(6, 108.0, 8.48, 98.84), _t(9, 105.0, 5.0, 99.75)
    pos = _pos(stop_price=99.75)
    assert sr.plan(pos, [t1, t2, t3], 0.12, "entry_record")["new_stop"] == 95.04
    out = sr.plan(pos, [t1, t3], 0.12, "entry_record")
    assert (out["status"], out["reason"]) == ("listed", "a_tighten_line_is_missing")
    # a missing line that cannot change the replay (both stops above the buy
    # price: the later, higher price decides either way) is not a fault
    high = [_t(4, 110.0, 12.0, 96.8), _t(9, 120.0, 5.0, 114.0), _t(12, 130.0, 5.0, 123.5)]
    full = sr.plan(_pos(stop_price=123.5), high, 0.12, "entry_record")
    part = sr.plan(_pos(stop_price=123.5), [high[0], high[2]], 0.12, "entry_record")
    assert full["new_stop"] == part["new_stop"] == 114.4


def _move(day, reason, before, after):
    return {"at": (BUY + timedelta(days=day)).isoformat() + "+00:00", "reason": reason,
            "before": {"stop": before, "entry": 100.0}, "after": {"stop": after, "entry": 100.0}}


def test_the_holdings_own_stop_log_must_agree_with_the_journal():
    """First review: the stop-move log on the holding (since 9 Dec) is a
    second witness. A tighten in it with no journal line = a line is missing;
    any other writer of the stop after the tightening began = not replayed."""
    high = [_t(4, 110.0, 12.0, 96.8), _t(9, 120.0, 5.0, 114.0), _t(12, 130.0, 5.0, 123.5)]
    pos = _pos(stop_price=123.5)
    pos.trade_evidence["stop_moves"] = [_move(9, "DANGER_TIGHTEN", 96.8, 114.0),
                                        _move(12, "DANGER_TIGHTEN", 114.0, 123.5)]
    assert sr.plan(pos, high, 0.12, "entry_record")["new_stop"] == 114.4
    out = sr.plan(pos, [high[0], high[2]], 0.12, "entry_record")           # the chain alone cannot see this gap
    assert (out["status"], out["reason"]) == ("listed", "a_tighten_line_is_missing")
    # something else moved the stop after the first tighten
    pos = _pos()
    pos.trade_evidence["stop_moves"] = [_move(6, "RETAG_EXITS", 96.8, 95.0)]
    assert sr.plan(pos, OLD, 0.12, "entry_record")["reason"] == "stop_moved_by_something_else"
    pos.trade_evidence["stop_moves"] = [dict(_move(6, "RETAG_EXITS", 96.8, 95.0), at="not a time")]
    assert sr.plan(pos, OLD, 0.12, "entry_record")["reason"] == "stop_moved_by_something_else"
    # the owner's ticket stop at the buy, and a target-only change later, are not stop moves of that kind
    pos.trade_evidence["stop_moves"] = [_move(0, "OWNER_LEVELS", 95.0, 88.0),
                                        _move(7, "VALUATION_REMARK", 96.8, 96.8), "damaged row"]
    assert sr.plan(pos, OLD, 0.12, "entry_record")["status"] == "reset"


def test_an_alert_the_fixed_code_wrote_since_22_dec_decides_the_replay():
    """Critic: this is the COMMON alert, not a corner. Since the fix a tripwire
    on a narrowed holding computes price x (1 - entry width), finds the narrow
    stop already above it and writes an alert - at 125: 125 x 0.88 = 110.00."""
    assert sr.plan(_pos(), OLD + [_a(15, 125.0, 12.0)], 0.12, "entry_record")["new_stop"] == 110.0
    assert sr.plan(_pos(), OLD + [_a(15, 121.0, 12.0), _a(16, 129.0, 12.0)], 0.12, "entry_record")["new_stop"] == 113.52
    # an alert of the OLD code (its 5% leash, a price it could not tighten at) never raises the replay
    assert sr.plan(_pos(), OLD + [_a(11, 119.0, 5.0)], 0.12, "entry_record")["new_stop"] == 105.6


def test_a_holding_bought_before_entry_records_is_listed_whatever_its_first_recorded_move_says():
    """Third review: accepting the stop before the first recorded move (the
    live code's own reading for holdings bought before 12 Nov) reset holdings
    whose earlier tighten line was lost, on a width that was not the entry
    width. It is not a record of the entry: listed."""
    pos = _pos()
    pos.trade_evidence = {"schema": 1, "trade_id": "t", "amendments_omitted": 0, "entry": {"status": "unavailable"},
                          "amendments": [dict(_move(4, "DANGER_TIGHTEN", 88.0, 96.8), id="a1")]}
    out = sr.plan(pos, OLD, 0.12, "first_recorded_move")
    assert (out["status"], out["reason"], out["width_source"]) == (
        "listed", "entry_width_not_on_record", "first_recorded_move")


def test_one_paisa_is_not_the_same_stop():
    """Third review: 114.00 and 114.01 were 'equal'. A fixed-code tighten that
    lifted the stop by one paisa and whose journal line is lost then passed the
    reproduction AND was skipped in the stop log as 'a target-only change':
    the stop was written Rs 8.41 under what the fixed code itself had set."""
    pos = _pos(stop_price=114.01)
    pos.trade_evidence["stop_moves"] = [_move(15, "DANGER_TIGHTEN", 114.0, 114.01)]
    out = sr.plan(pos, OLD, 0.12, "entry_record")                         # the 129.56 -> 114.01 line is lost
    assert (out["status"], out["reason"]) == ("listed", "record_does_not_reproduce_the_stop")
    full = OLD + [_t(15, 129.56, 12.0, 114.01)]
    assert sr.plan(pos, full, 0.12, "entry_record") == {"status": "unaffected", "ticker": "AAA.NS", "stop": 114.01}
    # the stop log alone: a one-paisa tighten is a stop move, and it needs its journal line
    pos2 = _pos()
    pos2.trade_evidence["stop_moves"] = [_move(8, "DANGER_TIGHTEN", 113.99, 114.01)]
    assert sr.plan(pos2, OLD, 0.12, "entry_record")["reason"] == "a_tighten_line_is_missing"
    res = sr.plan(_pos(), OLD, 0.12, "entry_record")
    assert sr.may_write(res, 114.01) is False                             # judged at 114.00, now 114.01


def test_a_corrected_buy_price_is_read_from_the_journal_when_there_is_no_fill_record():
    """Third review (critic): owner ticket bought before entry records at 100
    with a -10% stop (90); buy price corrected to 104; the first tighten read
    13.46% off 90 against 104 -> 130 x 0.8654 = 112.50; then 120 at 5% ->
    114.00. On the typed 10% the rule 'reset' 114.00 to 112.50 although the
    fixed code would hold 117.00. The correction line lists it."""
    pos = _pos(entry_price=104.0, reasoning="OWNER BUY. Custom levels: stop -10% (Rs 90.0)")
    pos.trade_evidence = {"schema": 1, "trade_id": "t", "entry": {"status": "unavailable"}, "amendments": []}
    lines = [_t(9, 130.0, 13.46, 112.5), _t(14, 120.0, 5.0, 114.0)]
    fix = {"ts": (BUY + timedelta(days=3)).isoformat(), "action": "TRADE_PRICE_CORRECTED", "ticker": "AAA.NS",
           "kind": "open", "before": {"entry": 100.0}, "after": {"entry": 104.0}}
    out = sr.plan(pos, lines + [fix], 0.10, "owner_ticket_note")
    assert (out["status"], out["reason"]) == ("listed", "buy_price_changed_since_entry")
    # a correction of an earlier, CLOSED trade of the same stock, or one before this buy, says nothing about this holding
    closed = dict(fix, kind="closed")
    early = dict(fix, ts=(BUY - timedelta(days=5)).isoformat())
    healthy = _pos()
    assert sr.plan(healthy, OLD + [closed, early], 0.12, "entry_record")["status"] == "reset"
    assert sr.plan(healthy, OLD + [fix], 0.12, "entry_record")["reason"] == "buy_price_changed_since_entry"
    assert "TRADE_PRICE_CORRECTED" in sr.ACTIONS                           # the job asks the archive for them


def test_a_ticket_holding_whose_own_log_shows_a_tighten_the_journal_lacks_is_listed():
    owner = _pos(reasoning="OWNER BUY. Custom levels: stop -12% (Rs 88)")
    owner.trade_evidence["stop_moves"] = [_move(9, "DANGER_TIGHTEN", 96.8, 114.0)]
    out = sr.plan(owner, [], 0.12, "owner_ticket_note")
    assert (out["status"], out["reason"]) == ("listed", "a_tighten_line_is_missing")
    # third review: a tighten from before the stop log began (9 Dec) is in the full record only
    older = _pos(reasoning="OWNER BUY. Custom levels: stop -12% (Rs 88)")
    older.trade_evidence["amendments"] = [dict(_move(4, "DANGER_TIGHTEN", 88.0, 96.8), id="a1")]
    assert sr.plan(older, [], 0.12, "owner_ticket_note")["reason"] == "a_tighten_line_is_missing"


def test_an_alert_whose_rounded_leash_is_the_entry_width_is_replayed_with_the_width():
    # width 12.34565%: a fixed-code alert line says 12.35
    w = (100000.0 - 87654.35) / 100000.0
    pos = _pos(entry_price=100000.0, stop_price=118750.0)
    pos.trade_evidence["entry"]["fill"] = {"price": 100000.0, "stop": 87654.35}
    lines = [_t(4, 120000.0, 12.35, round(120000.0 * (1 - w), 2)), _t(9, 125000.0, 5.0, 118750.0),
             _a(12, 131000.0, 12.35)]
    assert sr.plan(pos, lines, w, "entry_record")["new_stop"] == round(131000.0 * (1 - w), 2) == 114827.2


def test_only_the_holdings_own_lines_since_its_buy_are_read_once_each():
    earlier = _t(-20, 150.0, 5.0, 142.5)                     # an earlier holding of the same stock
    other = _t(5, 500.0, 5.0, 475.0, ticker="BBB.NS")
    no_time = dict(_t(6, 111.0, 12.0, 97.68), ts="not a time")
    lines = [earlier, other, no_time, OLD[1], OLD[0], dict(OLD[0]), dict(OLD[1])]
    own = sr.lines_for(_pos(), lines)
    assert [r["price"] for r in own] == [110.0, 120.0]
    assert sr.plan(_pos(), lines, 0.12, "entry_record")["new_stop"] == 105.6
    # the buy's booked time is the bound when it is later than the entry date
    late = _pos()
    late.trade_evidence["entry"]["at"] = (BUY + timedelta(days=6)).isoformat()
    assert [r["price"] for r in sr.lines_for(late, OLD)] == [120.0]


def test_the_write_check_never_raises_a_stop_and_needs_the_stop_it_judged():
    res = sr.plan(_pos(), OLD, 0.12, "entry_record")
    assert sr.may_write(res, 114.0) is True
    assert sr.may_write(res, 118.0) is False                 # the stop moved since it was judged
    assert sr.may_write(res, None) is False
    assert sr.may_write(dict(res, new_stop=113.97), 114.0) is False        # under 5 paise
    assert sr.may_write(dict(res, new_stop=114.5), 114.0) is False         # up: never
    assert sr.may_write(dict(res, new_stop=float("nan")), 114.0) is False
    assert sr.may_write({"status": "listed"}, 114.0) is False
    assert sr.may_write(dict(res, status="listed"), 114.0) is False        # only a "reset" answer is written


def _simulate(rng, entry, width, cat):
    """The old and the fixed danger code side by side on one random path."""
    entry_stop = round(entry * (1 - width), 2)
    old = fixed = entry_stop
    lines, price = [], entry
    for day in range(1, rng.randint(2, 9)):
        price = round(price * (1 + rng.uniform(-0.04, 0.09)), 2)
        cur = (entry - old) / entry if 0 < old < entry else 0.0
        leash = max(0.025, cat, cur)
        new = round(price * (1 - leash), 2)
        if new > old:
            old = new
            lines.append(_t(day, price, round(leash * 100, 2), new))
        else:
            lines.append(_a(day, price, round(leash * 100, 2)))
        new_fixed = round(price * (1 - max(0.025, cat, width)), 2)
        fixed = max(fixed, new_fixed)
    return entry_stop, old, fixed, lines


def test_the_replay_equals_the_fixed_code_on_random_paths_and_never_goes_up():
    rng = random.Random(53)
    resets = 0
    for _ in range(600):
        entry = round(rng.uniform(40, 4000), 2)
        width = rng.choice([0.05, 0.068, 0.10, 0.123456, 0.15])
        cat = rng.choice([0.05, 0.05, 0.10])
        entry_stop, old, fixed, lines = _simulate(rng, entry, width, cat)
        if not any(r["action"] == "DANGER_TIGHTEN" for r in lines):
            continue
        pos = _pos(entry_price=entry, stop_price=old)
        pos.trade_evidence["entry"]["fill"] = {"price": entry, "stop": entry_stop}
        w = (entry - entry_stop) / entry
        out = sr.plan(pos, lines, w, "entry_record")
        assert out["status"] in ("reset", "unaffected"), out
        if out["status"] == "reset":
            resets += 1
            assert out["new_stop"] <= old - sr.MIN_CHANGE
            assert out["new_stop"] >= entry_stop - sr.SAME
            # the recorded leash is rounded to 0.01 of a percent: a paisa per Rs 100 of price
            assert abs(out["new_stop"] - fixed) <= 0.011 + entry * 0.0003, (out, fixed)
        else:
            assert abs(old - fixed) <= sr.MIN_CHANGE + 0.011 + entry * 0.0003, (old, fixed)
    assert resets > 50


# ------------------------------------------------- fourth review (23 Dec) --
def _ticket_holding():
    """The third review's holding: an owner ticket bought before entry records
    at 100 with a -10% stop (90), buy price corrected to 104."""
    pos = _pos(entry_price=104.0, stop_price=115.9, reasoning="OWNER BUY. Custom levels: stop -10% (Rs 90.0)")
    pos.trade_evidence = {"schema": 1, "trade_id": "t", "entry": {"status": "unavailable"}, "amendments": []}
    lines = [_t(9, 130.0, 13.46, 112.5), _t(14, 122.0, 5.0, 115.9)]
    return pos, lines


def test_a_correction_of_the_held_stock_is_not_folded_into_one_of_a_closed_trade_made_in_the_same_tap():
    """Fourth review: "Correct all flagged" writes the closed trade's line and
    the held one's with ONE time stamp, and correction lines carry no price,
    so the second was dropped as a copy of the first. When the closed one came
    first (always in memory, about half the time from the archive) the holding
    was 'reset' 115.90 -> 112.50, Rs 4.50 under the 117.00 the fixed code holds."""
    pos, lines = _ticket_holding()
    at = (BUY + timedelta(days=3, microseconds=123456)).isoformat()
    opened = {"ts": at, "action": "TRADE_PRICE_CORRECTED", "ticker": "AAA.NS", "kind": "open", "id": "r2",
              "before": {"entry": 100.0}, "after": {"entry": 104.0}}
    closed = dict(opened, kind="closed", id="r1", before={"entry": 96.0}, after={"entry": 97.0})
    for order in ([closed, opened], [opened, closed]):
        own = sr.lines_for(pos, order + lines)
        assert [r.get("kind") for r in own if r["action"] == "TRADE_PRICE_CORRECTED"] == [r["kind"] for r in order]
        out = sr.plan(pos, order + lines, 0.10, "owner_ticket_note")
        assert (out["status"], out["reason"]) == ("listed", "buy_price_changed_since_entry"), order
    # the same line read from two copies of the journal is still one fact: listed, no crash
    assert sr.plan(pos, [opened, dict(opened)] + lines, 0.10, "owner_ticket_note")["status"] == "listed"


def test_a_category_floor_a_hair_above_the_entry_width_is_kept_on_an_alert():
    """Fourth review: positional buy 59.2296, entry stop 53.31 = 9.9943% wide;
    the category floor is 10%. Tightens at 63.00 and 64.05 (leash 10.0) ->
    56.70, 57.64; then an 'already tighter' alert at 64.05, leash 10.0. That
    10.0 is the floor, not the width rounded (9.99): replayed with the width
    it gave 57.65, one paisa ABOVE the stop, and a healthy holding was listed."""
    pos = _pos(entry_price=59.2296, stop_price=57.64, mode="positional")
    pos.trade_evidence["entry"]["fill"] = {"price": 59.2296, "stop": 53.31}
    w = (59.2296 - 53.31) / 59.2296
    lines = [_t(4, 63.00, 10.0, 56.70), _t(9, 64.05, 10.0, 57.64)]
    healthy = {"status": "unaffected", "ticker": "AAA.NS", "stop": 57.64}
    assert sr.plan(pos, lines, w, "entry_record") == healthy
    assert sr.plan(pos, lines + [_a(10, 64.05, 10.0)], w, "entry_record") == healthy
    # a leash BELOW the width (an old-code alert at its narrow 5%: 119 x 0.95 = 113.05, under the
    # 114.00 it held) is still replayed with the width: 119 x 0.88 = 104.72, below the 105.60 of
    # the second tighten, so 105.60 stands - with its own 5% the replay would say 113.05
    assert sr.plan(_pos(), OLD + [_a(11, 119.0, 5.0)], 0.12, "entry_record")["new_stop"] == 105.6


def test_a_replay_above_todays_stop_is_listed_never_written():
    """The one answer no healthy record gives: the stop now sits BELOW the
    entry stop on record (something lowered it that no line shows). The step
    only ever lowers a stop, so this holding is listed."""
    out = sr.plan(_pos(stop_price=85.0), [_t(4, 100.0, 15.0, 85.0)], 0.12, "entry_record")
    assert (out["status"], out["reason"]) == ("listed", "record_and_rule_disagree")
    assert (out["replay"], out["stop"]) == (88.0, 85.0)


def test_the_holdings_amendment_rows_are_a_witness_too():
    """Fourth review (critic): buy 67.33, entry stop 60.60. Old code: 71.15 at
    the 10% floor -> 64.04; 73.80 at 10% -> 66.42; then the category stop was
    cut to 5%: 70.30 -> 66.78. With the middle line lost the chain passes (the
    5% leash covers the 4.9% between 67.33 and 64.04) and the replay lands at
    64.04, Rs 2.38 under the fixed code's 66.42. The holding's amendment rows
    (kept since 12 Nov) show the lost tighten: listed."""
    t1, t2, t3 = _t(3, 71.15, 10.0, 64.04), _t(6, 73.80, 10.0, 66.42), _t(9, 70.30, 5.0, 66.78)

    def holding(rows):
        pos = _pos(entry_price=67.33, stop_price=66.78, mode="positional")
        pos.trade_evidence["entry"]["fill"] = {"price": 67.33, "stop": 60.60}
        pos.trade_evidence["amendments"] = rows
        return pos
    w = (67.33 - 60.60) / 67.33
    rows = [dict(_move(3, "DANGER_TIGHTEN", 60.60, 64.04), id="a1"),
            dict(_move(6, "DANGER_TIGHTEN", 64.04, 66.42), id="a2"),
            dict(_move(9, "DANGER_TIGHTEN", 66.42, 66.78), id="a3")]
    assert sr.plan(holding(rows), [t1, t2, t3], w, "entry_record")["new_stop"] == 66.42
    out = sr.plan(holding(rows), [t1, t3], w, "entry_record")
    assert (out["status"], out["reason"]) == ("listed", "a_tighten_line_is_missing")
    # another writer of the stop in the amendment rows, once the tightening began
    other = rows + [dict(_move(7, "RETAG_EXITS", 66.42, 66.0), id="a4")]
    assert sr.plan(holding(other), [t1, t2, t3], w, "entry_record")["reason"] == "stop_moved_by_something_else"
    # a target-only amendment (a valuation re-mark) is not a stop move
    remark = rows + [dict(_move(7, "VALUATION_REMARK", 66.42, 66.42), id="a5")]
    assert sr.plan(holding(remark), [t1, t2, t3], w, "entry_record")["new_stop"] == 66.42
    # THE STATED LIMIT, pinned: with the lost line in neither log, nothing can see it
    assert sr.plan(holding([]), [t1, t3], w, "entry_record")["new_stop"] == 64.04


def test_five_paise_is_five_paise_whatever_the_floats_say():
    """Fourth review: 108.05 - 108.00 is 0.0499999 in floats, so a stop exactly
    5 paise above the replay was 'unaffected' at some prices and reset at
    others. Compared to the paisa: 5 paise is written, 4 is not."""
    def holding(stop):
        pos = _pos(stop_price=stop)
        pos.trade_evidence["entry"]["fill"] = {"price": 100.0, "stop": 90.0}
        return pos
    five = [_t(4, 120.0, 10.0, 108.0), _t(9, 113.74, 5.0, 108.05)]
    out = sr.plan(holding(108.05), five, 0.10, "entry_record")
    assert (out["status"], out["old_stop"], out["new_stop"]) == ("reset", 108.05, 108.0)
    assert sr.may_write(out, 108.05) is True
    four = [_t(4, 120.0, 10.0, 108.0), _t(9, 113.73, 5.0, 108.04)]
    assert sr.plan(holding(108.04), four, 0.10, "entry_record") == {
        "status": "unaffected", "ticker": "AAA.NS", "stop": 108.04}
    assert sr.may_write(dict(out, old_stop=108.04), 108.04) is False
    assert sr.may_write(dict(out, new_stop=0.0), 108.05) is False          # never to a price of nothing
    assert sr.may_write(dict(out, new_stop=-5.0), 108.05) is False         # nor to a negative one
