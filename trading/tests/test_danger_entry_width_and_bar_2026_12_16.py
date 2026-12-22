"""Rows S25 + S26 (owner "OK"): the danger layer's two remaining faults.

S25 (EXR-08 / XR-060B): the leash floor read the stop width off the CURRENT
stop, so after one tighten lifted the stop above the buy price the width read
0 and the next leash fell to the category's 5% - a 12% stop accepted at entry
ended at 5%. The width accepted at entry is now kept on the holding.

S26 (EXR-09): with no memory of which bar it judged, a stored daily bar that
did not advance (the morning top-up missed it) fired the same tripwires again
the next day and sold another half (1,000 -> 500 -> 250). The bar that caused
an action is kept on the holding; the same bar never acts twice.
"""
from __future__ import annotations

from datetime import datetime

import pandas as pd
import pytest

from trading import danger
from trading.engine import TradingEngine
from trading.orders import apply_custom_levels
from trading.paper import PaperPosition

from trading.tests.test_danger_guard_2026_11_27 import _book, _frame, _hours   # noqa: F401


def _one_fire(monkeypatch, n=1):
    ids = list(danger.VERIFIED)[:n]
    monkeypatch.setattr(danger, "evaluate_stock", lambda *a, **k: list(ids))
    monkeypatch.setattr(danger, "auto_mode_active", lambda *a, **k: True)
    monkeypatch.setattr(danger, "externals_for", lambda *a, **k: {})


def _next_bar(hist):
    df = next(iter(hist.values()))
    nxt = _frame(len(df) + 1)
    nxt.index = pd.bdate_range(df.index[0], periods=len(df) + 1)
    return {t: nxt for t in hist}


def _single(tmp_path, *, entry=100.0, stop=88.0, width=None, evidence=None):
    eng, p, prices, hist = _book(tmp_path, n=1)
    t = next(iter(p.positions))
    pos = p.positions[t]
    pos.entry_price, pos.stop_price, pos.peak_price = entry, stop, entry
    pos.target_price = entry * 2
    if width is not None:
        pos.entry_stop_width, pos.entry_stop_width_source = width, "entry"
    if evidence is not None:
        pos.trade_evidence = evidence
    return eng, p, t, pos, hist


# ------------------------------------------------------------------- S25

def test_a_12pct_entry_stop_is_never_tightened_narrower_after_the_stop_passes_the_buy_price(tmp_path, monkeypatch):
    """The XR-060B trace: day 1 the leash is 12% and lifts the stop above the
    buy price; day 2 (a new bar) the old code read the width as 0 and set a 5%
    leash. Now the leash stays 12% of the price, so the stop does not move."""
    _one_fire(monkeypatch)
    eng, p, t, pos, hist = _single(tmp_path, width=0.12)
    eng._danger_pass({t: 120.0}, hist, datetime.utcnow())
    assert pos.stop_price == pytest.approx(120.0 * 0.88)          # 105.6, above the buy price
    p.danger_acted = {"day": "1999-01-01", "tickers": []}
    eng._danger_pass({t: 120.0}, _next_bar(hist), datetime.utcnow())
    assert pos.stop_price == pytest.approx(120.0 * 0.88), "narrower than the 12% accepted at entry"
    last = [e for e in p.decision_journal if e.get("ticker") == t][-1]
    assert last["leash_pct"] == 12.0 and last["entry_width_source"] == "entry"


def test_an_older_holding_reads_its_width_from_the_entry_record_and_keeps_it(tmp_path, monkeypatch):
    _one_fire(monkeypatch)
    ev = {"schema": 1, "trade_id": "x", "entry": {"fill": {"price": 100.0, "stop": 88.0}},
          "amendments": [], "amendments_omitted": 0}
    eng, p, t, pos, hist = _single(tmp_path, stop=105.0, evidence=ev)   # stop already above the buy price
    assert pos.entry_stop_width == 0.0
    eng._danger_pass({t: 120.0}, hist, datetime.utcnow())
    assert pos.entry_stop_width == pytest.approx(0.12)
    assert pos.entry_stop_width_source == "entry_record"
    assert pos.stop_price == pytest.approx(120.0 * 0.88)


def test_with_no_record_the_unmoved_stop_is_read_once_and_kept(tmp_path, monkeypatch):
    """No width and no entry record: the stop still below the buy price is the
    reading (as before) - and it is now kept, so after the tighten lifts the
    stop above the buy price the next leash is still that width."""
    _one_fire(monkeypatch)
    eng, p, t, pos, hist = _single(tmp_path, stop=88.0)
    pos.trade_evidence = {}
    eng._danger_pass({t: 120.0}, hist, datetime.utcnow())
    assert pos.entry_stop_width == pytest.approx(0.12)
    assert pos.entry_stop_width_source == "current_stop"
    p.danger_acted = {"day": "1999-01-01", "tickers": []}
    eng._danger_pass({t: 125.0}, _next_bar(hist), datetime.utcnow())
    assert pos.stop_price == pytest.approx(125.0 * 0.88)


def test_unknown_width_falls_back_to_the_category_stop():
    pos = PaperPosition(ticker="A.NS", qty=1, entry_price=100.0, entry_date=datetime(2026, 1, 1),
                        sector="IT", peak_price=100.0, entry_score=70.0, reasoning="x",
                        stop_price=0.0)
    assert TradingEngine._entry_stop_width(pos) == (0.0, "unknown")


def test_the_owner_ticket_stop_is_the_width_accepted_at_entry():
    pos = PaperPosition(ticker="A.NS", qty=1, entry_price=200.0, entry_date=datetime(2026, 1, 1),
                        sector="IT", peak_price=200.0, entry_score=70.0, reasoning="x",
                        stop_price=190.0, entry_stop_width=0.05, entry_stop_width_source="entry")
    apply_custom_levels(pos, 8.0, None)
    assert pos.entry_stop_width == pytest.approx(0.08)
    assert pos.entry_stop_width_source == "owner_ticket"


def test_the_width_and_the_bar_survive_a_save_and_an_older_file_still_loads():
    pos = PaperPosition(ticker="A.NS", qty=1, entry_price=100.0, entry_date=datetime(2026, 1, 1),
                        sector="IT", peak_price=100.0, entry_score=70.0, reasoning="x",
                        stop_price=88.0, entry_stop_width=0.12, entry_stop_width_source="entry",
                        danger_bar="2026-12-15")
    back = PaperPosition.from_dict(pos.to_dict())
    assert (back.entry_stop_width, back.entry_stop_width_source, back.danger_bar) == (0.12, "entry", "2026-12-15")
    old = pos.to_dict()
    for k in ("entry_stop_width", "entry_stop_width_source", "danger_bar"):
        old.pop(k)
    back = PaperPosition.from_dict(old)
    assert (back.entry_stop_width, back.entry_stop_width_source, back.danger_bar) == (0.0, "", "")
    bad = pos.to_dict()
    bad["entry_stop_width"] = "nan?"
    assert PaperPosition.from_dict(bad).entry_stop_width == 0.0


# ------------------------------------------------------------------- S26

def test_the_same_bar_on_a_new_day_sells_no_second_half(tmp_path):
    eng, p, prices, hist = _book(tmp_path, n=4)
    eng._danger_pass(prices, hist, datetime.utcnow())
    assert len(p.trades) == 4 and {pos.qty for pos in p.positions.values()} == {500}
    p.danger_acted = {"day": "1999-01-01", "tickers": []}          # a new day
    eng._danger_pass(prices, hist, datetime.utcnow())               # the bar did not advance
    assert len(p.trades) == 4, "the same bar sold another half"
    assert {pos.qty for pos in p.positions.values()} == {500}
    same = [e for e in p.decision_journal if e.get("action") == "DANGER_SAME_BAR"]
    assert len(same) == 4 and all(e["bar"] == str(next(iter(hist.values())).index[-1].date()) for e in same)
    # once per bar per day: a third pass the same day writes no more lines
    eng._danger_pass(prices, hist, datetime.utcnow())
    assert len([e for e in p.decision_journal if e.get("action") == "DANGER_SAME_BAR"]) == 4
    assert len(p.trades) == 4


def test_a_same_bar_skip_does_not_use_up_the_day(tmp_path):
    """Review 16 Dec: the morning top-up can land the new bar after the first
    check of the day. The same-bar skip must leave the holding to be judged
    again; the new bar then acts the same day."""
    eng, p, prices, hist = _book(tmp_path, n=2)
    eng._danger_pass(prices, hist, datetime.utcnow())
    assert len(p.trades) == 2
    p.danger_acted = {"day": "1999-01-01", "tickers": []}          # a new day
    eng._danger_pass(prices, hist, datetime.utcnow())               # top-up not landed yet
    assert len(p.trades) == 2 and not p.danger_acted["tickers"]
    eng._danger_pass(prices, _next_bar(hist), datetime.utcnow())    # it lands at 09:55
    assert len(p.trades) == 4, "the new bar was never judged"
    assert set(p.danger_acted["tickers"]) == set(p.positions)


def test_the_same_bar_tightens_no_second_time(tmp_path, monkeypatch):
    _one_fire(monkeypatch)
    eng, p, t, pos, hist = _single(tmp_path, width=0.05, stop=95.0)
    eng._danger_pass({t: 120.0}, hist, datetime.utcnow())
    first = pos.stop_price
    assert first == pytest.approx(120.0 * 0.95)
    p.danger_acted = {"day": "1999-01-01", "tickers": []}
    eng._danger_pass({t: 130.0}, hist, datetime.utcnow())           # higher price, same bar
    assert pos.stop_price == first
    eng2_hist = _next_bar(hist)
    p.danger_acted = {"day": "1998-01-01", "tickers": []}
    eng._danger_pass({t: 130.0}, eng2_hist, datetime.utcnow())      # a new bar acts again
    assert pos.stop_price == pytest.approx(130.0 * 0.95)


def test_a_waiting_half_exit_does_not_mark_the_bar(tmp_path, monkeypatch):
    """A half sale that waits for a fresh price has not acted: the next check
    retries it on the same bar."""
    eng, p, prices, hist = _book(tmp_path, n=1)
    t = next(iter(p.positions))
    monkeypatch.setattr(eng, "_fresh_fill_price", lambda *a, **k: None)
    eng._danger_pass(prices, hist, datetime.utcnow())
    assert p.positions[t].danger_bar == "" and p.positions[t].qty == 1000
    monkeypatch.undo()
    monkeypatch.setenv("SB_IGNORE_MARKET_HOURS", "1")
    eng._danger_pass(prices, hist, datetime.utcnow())
    assert p.positions[t].qty == 500 and p.positions[t].danger_bar != ""


def test_every_buy_keeps_the_stop_width_it_was_opened_with(tmp_path):
    """engine._open records the width at the buy: an 8% ATR stop (92 on 100)
    is kept as 0.08, so no later tighten can make it narrower."""
    from trading.tests.test_atr_stop_2026_10_05 import _engine, _pick, _bars
    e = _engine(tmp_path)
    e._open(_pick("JUMPY.NS", _bars(0.04)), 100, 100.0, datetime(2026, 10, 6, 4, 0))
    pos = e.portfolio.positions["JUMPY.NS"]
    assert pos.stop_price == pytest.approx(92.0)
    assert pos.entry_stop_width == pytest.approx(0.08)
    assert pos.entry_stop_width_source == "entry"


@pytest.mark.parametrize("bad", ["nan?", 1.5, -0.2, 0, float("nan"), None])
def test_a_stored_width_outside_0_to_1_loads_as_unknown(bad):
    pos = PaperPosition(ticker="A.NS", qty=1, entry_price=100.0, entry_date=datetime(2026, 1, 1),
                        sector="IT", peak_price=100.0, entry_score=70.0, reasoning="x")
    d = pos.to_dict()
    d["entry_stop_width"] = bad
    assert PaperPosition.from_dict(d).entry_stop_width == 0.0



def _amend(reason, before_stop, after_stop, entry=100.0, stop_pct=None):
    return {"reason": reason, "before": {"stop": before_stop, "entry": entry},
            "after": {"stop": after_stop, "entry": entry},
            "details": ({"stop_pct": stop_pct} if stop_pct else {})}


def _legacy(stop, evidence):
    return PaperPosition(ticker="A.NS", qty=1, entry_price=100.0, entry_date=datetime(2026, 10, 1),
                         sector="IT", peak_price=100.0, entry_score=70.0, reasoning="x",
                         stop_price=stop, trade_evidence=evidence)


def test_an_older_holding_with_an_owner_ticket_stop_reads_the_owners_stop():
    """Review 16 Dec: the fill's stop (95, the engine's) was replaced by the
    owner's ticket (85). The owner's 15% is the accepted width - either way."""
    ev = {"entry": {"fill": {"price": 100.0, "stop": 95.0}},
          "amendments": [_amend("OWNER_LEVELS", 95.0, 85.0, stop_pct=15.0)], "amendments_omitted": 0}
    assert TradingEngine._entry_stop_width(_legacy(85.0, ev)) == (pytest.approx(0.15), "owner_ticket")
    ev = {"entry": {"fill": {"price": 100.0, "stop": 88.0}},
          "amendments": [_amend("OWNER_LEVELS", 88.0, 95.0, stop_pct=5.0)], "amendments_omitted": 0}
    assert TradingEngine._entry_stop_width(_legacy(95.0, ev)) == (pytest.approx(0.05), "owner_ticket")
    # a target-only ticket does not count as the owner's stop
    ev = {"entry": {"fill": {"price": 100.0, "stop": 88.0}},
          "amendments": [_amend("OWNER_LEVELS", 88.0, 88.0)], "amendments_omitted": 0}
    assert TradingEngine._entry_stop_width(_legacy(88.0, ev)) == (pytest.approx(0.12), "entry_record")
    # the same, read from the stop-move list
    ev = {"entry": {"fill": {"price": 100.0, "stop": 95.0}}, "amendments": [],
          "stop_moves": [{"reason": "OWNER_LEVELS", "before": {"stop": 95.0, "entry": 100.0},
                          "after": {"stop": 85.0, "entry": 100.0}}]}
    assert TradingEngine._entry_stop_width(_legacy(85.0, ev)) == (pytest.approx(0.15), "owner_ticket")
    # an owner ticket AFTER a danger tighten is not the entry width
    ev = {"entry": {"fill": {"price": 100.0, "stop": 88.0}},
          "amendments": [_amend("DANGER_TIGHTEN", 88.0, 105.0), _amend("OWNER_LEVELS", 105.0, 97.0, stop_pct=3.0)],
          "amendments_omitted": 0}
    assert TradingEngine._entry_stop_width(_legacy(97.0, ev)) == (pytest.approx(0.12), "entry_record")


def test_a_holding_bought_before_evidence_reads_its_stop_before_the_first_recorded_move():
    """Critic 16 Dec: bought 20 Oct at 100 with a 12% stop (88), no entry
    evidence; tightened to 105.6 on 1 Dec, which recorded before.stop = 88."""
    ev = {"entry": {"status": "unavailable"},
          "amendments": [_amend("DANGER_TIGHTEN", 88.0, 105.6)], "amendments_omitted": 0}
    assert TradingEngine._entry_stop_width(_legacy(105.6, ev)) == (pytest.approx(0.12), "first_recorded_move")
    # rows dropped from the record: the first one kept is not the first move
    ev["amendments_omitted"] = 3
    assert TradingEngine._entry_stop_width(_legacy(105.6, ev)) == (0.0, "unknown")
    ev = {"entry": {"status": "unavailable"}, "amendments": [],
          "stop_moves": [{"reason": "DANGER_TIGHTEN", "before": {"stop": 88.0, "entry": 100.0},
                          "after": {"stop": 105.6, "entry": 100.0}}]}
    assert TradingEngine._entry_stop_width(_legacy(105.6, ev)) == (pytest.approx(0.12), "first_recorded_move")


# ------------------------------------------------------------ review 2 (21 Dec)

def test_a_trimmed_owner_ticket_is_read_from_the_holdings_own_note():
    """Review 2: two danger tightens can push the OWNER_LEVELS row out of the
    8 KB record on a ticket bought before the stop-move log. The ticket also
    wrote 'Custom levels: stop -10% (Rs 90)' into the holding's note, which is
    never trimmed - that width, not the fill's replaced 5% stop."""
    ev = {"entry": {"fill": {"price": 100.0, "stop": 95.0}},
          "amendments": [_amend("DANGER_TIGHTEN", 90.0, 104.0), _amend("DANGER_TIGHTEN", 104.0, 110.0)],
          "amendments_omitted": 1}
    pos = _legacy(110.0, ev)
    pos.reasoning = "OWNER BUY @ 100. Custom levels: stop \u221210% (\u20b990.0), target +25% (\u20b9125.0)."
    assert TradingEngine._entry_stop_width(pos) == (pytest.approx(0.10), "owner_ticket_note")
    pos.reasoning = "OWNER BUY @ 100. Custom levels: stop -7.5% (Rs 92.5)."
    assert TradingEngine._entry_stop_width(pos) == (pytest.approx(0.075), "owner_ticket_note")
    # a target-only ticket note is not a stop: the fill's stop stands
    pos.reasoning = "OWNER BUY @ 100. Custom levels: target +25% (\u20b9125.0)."
    assert TradingEngine._entry_stop_width(pos) == (pytest.approx(0.05), "entry_record")
    # the kept owner row still wins over the note (it is read first)
    ev2 = {"entry": {"fill": {"price": 100.0, "stop": 95.0}},
           "amendments": [_amend("OWNER_LEVELS", 95.0, 85.0, stop_pct=15.0)], "amendments_omitted": 0}
    pos2 = _legacy(85.0, ev2)
    pos2.reasoning = "Custom levels: stop \u221210% (\u20b990.0)."
    assert TradingEngine._entry_stop_width(pos2) == (pytest.approx(0.15), "owner_ticket")


def _forget_the_bar(p):
    """Reload every holding the way a book saved before S26 loads (no danger_bar)."""
    for t, pos in list(p.positions.items()):
        d = pos.to_dict()
        d.pop("danger_bar", None)
        p.positions[t] = PaperPosition.from_dict(d)


def test_a_half_sale_before_the_deploy_does_not_sell_again_on_the_same_bar(tmp_path):
    """Review 2: a holding that sold half before this build loads with no
    danger_bar. The bar is on the half sale's exit record - read it, so the
    stuck bar does not sell a second half (1000 -> 500 -> 250)."""
    eng, p, prices, hist = _book(tmp_path, n=1)
    t = next(iter(p.positions))
    eng._danger_pass(prices, hist, datetime.utcnow())
    assert p.positions[t].qty == 500 and len(p.trades) == 1
    _forget_the_bar(p)
    assert p.positions[t].danger_bar == ""
    p.danger_acted = {"day": "1999-01-01", "tickers": []}
    eng._danger_pass(prices, hist, datetime.utcnow())              # the bar did not advance
    assert p.positions[t].qty == 500 and len(p.trades) == 1, "sold a second half on the same bar"
    assert p.positions[t].danger_bar == str(next(iter(hist.values())).index[-1].date())
    # a new bar still acts
    p.danger_acted = {"day": "1998-01-01", "tickers": []}
    eng._danger_pass(prices, _next_bar(hist), datetime.utcnow())
    assert p.positions[t].qty == 250


def test_a_tighten_before_the_deploy_does_not_tighten_again_on_the_same_bar(tmp_path, monkeypatch):
    """Review 2: the bar of a pre-deploy tighten is on its DANGER_TIGHTEN record."""
    _one_fire(monkeypatch)
    eng, p, t, pos, hist = _single(tmp_path, width=0.05, stop=95.0)
    eng._danger_pass({t: 120.0}, hist, datetime.utcnow())
    first = p.positions[t].stop_price
    assert first == pytest.approx(120.0 * 0.95)
    _forget_the_bar(p)
    p.danger_acted = {"day": "1999-01-01", "tickers": []}
    eng._danger_pass({t: 130.0}, hist, datetime.utcnow())          # higher price, same bar
    assert p.positions[t].stop_price == first, "tightened a second time on the same bar"
    p.danger_acted = {"day": "1998-01-01", "tickers": []}
    eng._danger_pass({t: 130.0}, _next_bar(hist), datetime.utcnow())
    assert p.positions[t].stop_price == pytest.approx(130.0 * 0.95)


def test_a_non_danger_partial_sale_does_not_count_as_the_bar(tmp_path):
    """Only a danger half sale names the bar: an exit record without the
    danger gate (another kind of partial sale) leaves the bar unknown."""
    eng, p, prices, hist = _book(tmp_path, n=1)
    t = next(iter(p.positions))
    eng._danger_pass(prices, hist, datetime.utcnow())
    tr = p.trades[-1]
    assert tr.trade_evidence["exit"]["gates"]["danger"]["state"] == "passed"
    # review 3: every exit record carries a danger gate - another kind of sale
    # has it "skipped" (finish() fills missing gates), not absent
    tr.trade_evidence["exit"]["gates"]["danger"]["state"] = "skipped"
    _forget_the_bar(p)
    assert eng._danger_bar_on_record(p.positions[t]) == ""


def test_the_tightened_bar_is_kept_even_after_its_record_is_trimmed(tmp_path, monkeypatch):
    """The bar is kept on the holding itself, so it holds even when the
    DANGER_TIGHTEN row later leaves the 8 KB record."""
    _one_fire(monkeypatch)
    eng, p, t, pos, hist = _single(tmp_path, width=0.05, stop=95.0)
    eng._danger_pass({t: 120.0}, hist, datetime.utcnow())
    first = p.positions[t].stop_price
    ev = p.positions[t].trade_evidence
    ev["amendments"] = [r for r in ev.get("amendments", []) if r.get("reason") != "DANGER_TIGHTEN"]
    ev["amendments_omitted"] = int(ev.get("amendments_omitted") or 0) + 1
    p.danger_acted = {"day": "1999-01-01", "tickers": []}
    eng._danger_pass({t: 130.0}, hist, datetime.utcnow())
    assert p.positions[t].stop_price == first, "tightened again once the record was trimmed"
