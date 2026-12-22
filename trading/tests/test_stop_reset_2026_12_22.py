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
            assert out["new_stop"] >= entry_stop - sr.PAISA
            # the recorded leash is rounded to 0.01 of a percent: a paisa per Rs 100 of price
            assert abs(out["new_stop"] - fixed) <= 0.011 + entry * 0.0003, (out, fixed)
        else:
            assert abs(old - fixed) <= sr.MIN_CHANGE + 0.011 + entry * 0.0003, (old, fixed)
    assert resets > 50
