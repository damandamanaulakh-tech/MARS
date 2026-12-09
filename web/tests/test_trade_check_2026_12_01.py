"""Owner 1 Dec 2026: losing Intraday trades listed for review (nothing
deleted) and every closed trade checked against its own exit rule.

The trades are made by the REAL exit path (exits.check_exit recording its
gates, engine._close writing the ClosedTrade), so the check reads the shape
the live book stores, not a hand-made imitation of it.
"""
from __future__ import annotations

import html
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from trading import decision_evidence as de, quote_evidence as qe
from trading.config import Config
from trading.engine import TradingEngine
from trading.exits import check_exit
from trading.paper import ClosedTrade, Portfolio
from web import auth as auth_mod, db, exit_rule_check as erc, state
from web.main import app

NOW = datetime(2026, 11, 20, 5, 0)          # 10:30 IST, a Friday in session


@pytest.fixture
def eng(tmp_path, monkeypatch):
    cfg = Config(state_dir=str(tmp_path), mode="swing")
    cfg.apply_mode_preset()
    e = TradingEngine(cfg, Portfolio.fresh(cfg))
    monkeypatch.setattr(e, "_target_for", lambda *a, **k: 120.)
    monkeypatch.setattr(e, "_stop_for", lambda *a, **k: 95.)
    # _close refuses an intraday sale outside the session on the REAL clock;
    # the fixture's clock is NOW, so the session test reads NOW too.
    import trading.engine as engine_mod
    monkeypatch.setattr(engine_mod.ir, "in_session", lambda *a, **k: True)
    # Row X8 (8 Dec): a sale refuses a real-time price more than 60 s old by
    # the engine's clock. These records are booked at NOW, so the engine's
    # clock is NOW too (it read the real date, weeks after these quotes).
    from trading.tests.test_completed_intraday_2026_11_12 import freeze_engine
    freeze_engine(monkeypatch, NOW)
    return e


def _open(e, ticker="AAA.NS", mode=None):
    if mode:
        e.cfg.mode = mode
    pick = {"ticker": ticker, "score": 80., "components": {"momentum": 80.},
            "timing_pass": True, "reasoning": "fixture"}
    e._open(pick, 10, 100., NOW)
    pos = e.portfolio.positions[ticker]
    if mode:
        pos.mode = mode
    return pos


def _quotes(ticker, price, source="upstox", age_s=0, when=NOW):
    """A routed quote batch the way quote_router hands it to the engine."""
    received = when - timedelta(seconds=age_s)
    return qe.QuoteBatch({ticker: price},
                         evidence={ticker: qe.make(price, source, received)})


def _sell_by_rule(e, pos, price, score=80., days=0, source="upstox", age_s=0):
    """The engine's own exit path (engine.refresh): an exit decision on the
    routed quote, check_exit records its gates, _close writes the trade
    under the same capture."""
    when = NOW + timedelta(days=days)
    trace = de.exit_decision(pos, _quotes(pos.ticker, price, source, age_s, when), when)
    with de.capture(trace):
        hit, why = check_exit(pos, price, score, e.cfg, when)
        assert hit, "fixture must make the rule fire"
        e._close(pos.ticker, price, why, when)
    return e.portfolio.trades[-1]


def _sell_by_gate(e, pos, price, reason, gate, value, threshold):
    """The engine's own shape for the square-off / kill switch / rotation /
    drawdown closes: exit decision on the routed quote, de.put(gate,
    passed=True), _close under the capture."""
    trace = de.exit_decision(pos, _quotes(pos.ticker, price), NOW)
    de.put(trace, gate, value, threshold, passed=True, role="exit_trigger")
    with de.capture(trace):
        e._close(pos.ticker, price, reason, NOW)
    return e.portfolio.trades[-1]


# ------------------------------------------------------------ the rule --
def test_a_stop_that_really_fired_reads_met(eng):
    t = _sell_by_rule(eng, _open(eng), 94.)
    assert t.reason == "STOP_LOSS"
    r = erc.check_trade(t)
    assert r["verdict"] == erc.MET, r
    assert r["stop"] == 95. and "fired" in r["why"]


@pytest.mark.parametrize("price,score,days,reason", [
    (121., 80., 0, "TAKE_PROFIT"), (115., 1., 0, "SCORE_DECAY"), (115., 80., 50, "MAX_HOLD")])
def test_every_standard_rule_reads_met_when_it_fired(eng, price, score, days, reason):
    eng.cfg.max_hold_days = 40
    t = _sell_by_rule(eng, _open(eng), price, score, days)
    assert t.reason == reason
    assert erc.check_trade(t)["verdict"] == erc.MET


def test_a_trade_sold_under_a_rule_its_record_says_did_not_fire_reads_not_met(eng):
    pos = _open(eng)
    trace = de.exit_decision(pos, _quotes(pos.ticker, 101.), NOW)
    with de.capture(trace):
        hit, why = check_exit(pos, 101., 80., eng.cfg, NOW)   # nothing fires
        assert not hit
        eng._close(pos.ticker, 101., "STOP_LOSS", NOW)          # yet booked as a stop
    r = erc.check_trade(eng.portfolio.trades[-1])
    assert r["verdict"] == erc.NOT_MET
    assert "did NOT fire" in r["why"] and "101.00" in r["why"]


def test_a_passed_check_whose_numbers_contradict_it_reads_not_met(eng):
    t = _sell_by_rule(eng, _open(eng), 94.)
    bad = deepcopy(t)
    bad.trade_evidence["exit"]["gates"]["stop"]["value"] = 99.0   # above the 95 stop
    assert erc.check_trade(bad)["verdict"] == erc.NOT_MET


def test_a_stop_moved_after_the_buy_reads_check_and_names_the_layer(eng):
    pos = _open(eng)
    before = de.protection(pos)
    pos.stop_price = 99.0                                      # e.g. the danger leash
    pos.custom_levels = True
    de.amendment(pos, before, "DANGER_TIGHTEN", NOW, portfolio=eng.portfolio)
    t = _sell_by_rule(eng, pos, 98.5)
    assert t.reason == "STOP_LOSS"
    r = erc.check_trade(t)
    assert r["verdict"] == erc.CHECK
    assert any("danger layer tightened the stop" in n and "95.00 → 99.00" in n for n in r["notes"])


def test_a_split_restated_trade_reads_check_with_the_note(eng):
    t = _sell_by_rule(eng, _open(eng), 94.)
    t.ca_applied = ["AAA|2026-11-19"]
    r = erc.check_trade(t)
    assert r["verdict"] == erc.CHECK
    assert any("split/bonus" in n and "AAA|2026-11-19" in n for n in r["notes"])


def test_owner_taps_are_their_own_verdict(eng):
    pos = _open(eng)
    eng._close(pos.ticker, 101., "OWNER_SELL", NOW)
    r = erc.check_trade(eng.portfolio.trades[-1])
    assert r["verdict"] == erc.OWNER and "your SELL tap" in r["why"]


def _legacy(reason, entry=100., exit_=104.):
    gross = (exit_ - entry) * 10
    return ClosedTrade(ticker="OLD.NS", qty=10, entry_date=datetime(2026, 10, 1, 4, 0),
                       exit_date=datetime(2026, 10, 6, 5, 0), entry_price=entry,
                       exit_price=exit_, gross_pnl=gross, costs=5., net_pnl=gross - 5.,
                       reason=reason, sector="IT", entry_score=70., reasoning="fixture")


def test_a_trade_from_before_the_stored_checks_reads_no_record_never_met():
    r = erc.check_trade(_legacy("STOP_LOSS", exit_=94.))
    assert r["verdict"] == erc.NO_RECORD
    # the one contradiction prices alone can show
    assert erc.check_trade(_legacy("TAKE_PROFIT", exit_=97.))["verdict"] == erc.CHECK


def test_danger_half_exit_text_maps_to_the_danger_rule():
    assert erc.gate_for("DANGER: 2 verified tripwires fired on X (...) — exiting half.") == "danger"
    assert erc.gate_for("STOP_LOSS") == "stop" and erc.gate_for("OWNER_SELL") == "owner"
    assert erc.gate_for("SOMETHING_ELSE") is None


def test_a_sale_outside_market_hours_is_noted():
    t = _legacy("STOP_LOSS", exit_=94.)
    t.exit_date = datetime(2026, 10, 6, 11, 0)                 # 16:30 IST
    assert any("outside 09:15–15:30" in n for n in erc.check_trade(t)["notes"])


@pytest.mark.parametrize("utc_time,flagged", [
    ((10, 0, 25), True),        # 15:30:25 IST - the DABUR case (row S13 review, 9 Dec)
    ((10, 0, 0), False),        # 15:30:00 IST - the last second of the session
    ((9, 59, 59), False),
])
def test_a_sale_after_15_30_00_is_noted_to_the_second(utc_time, flagged):
    t = _legacy("STOP_LOSS", exit_=94.)
    t.exit_date = datetime(2026, 12, 8, *utc_time)
    assert any("outside 09:15–15:30" in n for n in erc.check_trade(t)["notes"]) is flagged


def test_one_unreadable_record_never_hides_the_rest(eng):
    good = _sell_by_rule(eng, _open(eng), 94.)

    class Broken:
        ticker, reason, net_pnl = "BROKEN.NS", "STOP_LOSS", -1.
        @property
        def trade_evidence(self):
            raise RuntimeError("bad record")
    out = erc.check_all([good, Broken()])
    assert out["total"] == 2 and out["counts"][erc.MET] == 1 and out["counts"][erc.CHECK] == 1


def test_a_square_off_reads_met_on_an_intraday_position_and_not_met_on_any_other(eng):
    ok = _sell_by_gate(eng, _open(eng, "SQ1.NS", mode="intraday"), 99., "SQUARE_OFF",
                       "square_off", de.stamp(NOW), "2026-11-20T09:55:00+00:00")
    assert erc.check_trade(ok)["verdict"] == erc.MET
    bad = _sell_by_gate(eng, _open(eng, "SQ2.NS", mode="swing"), 99., "SQUARE_OFF",
                        "square_off", de.stamp(NOW), "2026-11-20T09:55:00+00:00")
    r = erc.check_trade(bad)
    assert r["verdict"] == erc.NOT_MET and "'swing'" in r["why"]


def test_the_kill_switch_is_a_book_rule_with_the_day_it_read(eng):
    t = _sell_by_gate(eng, _open(eng), 103., "KILL_SWITCH", "kill_switch",
                      {"daily_pnl_pct": -0.025, "latched": True, "baseline": 5e7}, -0.02)
    r = erc.check_trade(t)
    assert r["verdict"] == erc.BOOK
    assert "-2.50%" in r["why"] and "-2.00%" in r["why"] and "not a rule on this stock" in r["why"]


def test_rotation_names_what_it_funded_and_checks_the_ninety_percent_bar(eng):
    lvl = {"min_progress": 0.9, "cash_trigger": 0.05}
    t = _sell_by_gate(eng, _open(eng, "ROT1.NS"), 118.5, "ROTATION_EXIT", "rotation",
                      {"progress_pct": 92.5, "target": 120., "fund_ticker": "NEW.NS"}, lvl)
    r = erc.check_trade(t)
    assert r["verdict"] == erc.MET and "NEW.NS" in r["why"] and "92.5%" in r["why"]
    short = _sell_by_gate(eng, _open(eng, "ROT2.NS"), 110., "ROTATION_EXIT", "rotation",
                          {"progress_pct": 50.0, "target": 120., "fund_ticker": "NEW.NS"}, lvl)
    assert erc.check_trade(short)["verdict"] == erc.NOT_MET


def test_a_rehearsed_rotation_sale_says_what_it_let_through(eng):
    """Since 2026-12-03 (row S11) the sale's record carries the picks the
    rehearsal showed it let open, and why each could not open before; a sale
    made before then says its buy was not rehearsed."""
    lvl = {"min_progress": 0.9, "rule": "sell only when the rehearsed buy opens"}
    t = _sell_by_gate(eng, _open(eng, "ROT3.NS"), 118.5, "ROTATION_EXIT", "rotation",
                      {"progress_pct": 92.5, "target": 120., "enables": ["NEW.NS"],
                       "refused_before": {"NEW.NS": "below_min_value_150000"}}, lvl)
    r = erc.check_trade(t)
    assert r["verdict"] == erc.MET
    assert "rehearsed first" in r["why"] and "NEW.NS" in r["why"]
    assert "below_min_value_150000" in r["why"]
    legacy = _sell_by_gate(eng, _open(eng, "ROT4.NS"), 118.5, "ROTATION_EXIT", "rotation",
                           {"progress_pct": 92.5, "target": 120., "fund_ticker": "NEW.NS"},
                           {"min_progress": 0.9, "cash_trigger": 0.05})
    assert "not rehearsed" in erc.check_trade(legacy)["why"]


@pytest.mark.parametrize("kind", ["cash_floor", "enables", "group"])
def test_the_rotation_records_the_engine_writes_read_true(tmp_path, monkeypatch, kind):
    """Review of 3 Dec: the wording was checked only on hand-built values, and
    a sale under the owner's 5% cash rule read 'the sale let today's picks buy
    more' when it bought nothing more. Each record here is written by the real
    rotation (the scenarios of trading/tests/test_rotation_stands_down)."""
    from trading.tests import test_rotation_stands_down_2026_11_27 as R
    if kind == "group":
        e = R._fully_deployed(tmp_path, monkeypatch, cash=20_00_000.0)
    else:
        e = R._book(tmp_path, monkeypatch,
                    cash=20_00_000.0 if kind == "cash_floor" else 50_000.0)
    sold = e._rotation_exits([R._pick()], R.NOW)
    assert sold and len(e.portfolio.trades) == len(sold)
    # (The verdict reads CHECK here only because the fixture's prices carry no
    # live-quote proof; the wording of the rule is what this test is about.)
    whys = [erc.check_trade(t)["why"] for t in e.portfolio.trades]
    assert all(w.startswith("The rotation (near-target sale to fund a pick) fired")
               for w in whys)
    if kind == "cash_floor":
        assert "floor" in whys[0] and "NEW.NS" in whys[0]
        assert "buy more" not in whys[0]
    elif kind == "enables":
        assert "let NEW.NS (refused before: " in whys[0]
    else:
        assert all("together with the sale of" in w and "NEW.NS" in w for w in whys)


def test_a_stale_or_unproven_exit_quote_reads_check(eng):
    # Row X8 (8 Dec): the engine no longer books a sale on a real-time price
    # more than 60 s old, but trades booked before it carry such quotes. The
    # sale is made on a fresh quote and its record is then aged, exactly as an
    # older record would read (the delayed-candle test below does the same).
    old = _sell_by_rule(eng, _open(eng, "OLDQ.NS"), 94.)
    q = old.trade_evidence["exit"]["quote"]
    q["received_at"] = (NOW - timedelta(seconds=erc.STALE_QUOTE_S + 60)).replace(tzinfo=timezone.utc).isoformat()
    q["receipt_age_seconds"] = erc.STALE_QUOTE_S + 60
    r = erc.check_trade(old)
    assert r["verdict"] == erc.CHECK and any("minutes old" in n for n in r["notes"])
    fresh = _sell_by_rule(eng, _open(eng, "NEWQ.NS"), 94., age_s=30)
    assert erc.check_trade(fresh)["verdict"] == erc.MET


def test_the_delayed_public_candle_is_named_but_not_flagged(eng):
    # engine._guard_delayed_exit judges a delayed candle on the REAL clock,
    # so the sale is made on a live quote and the recorded source is then
    # the delayed candle's, exactly as the record would carry it.
    t = _sell_by_rule(eng, _open(eng, "DLY.NS"), 94.)
    t.trade_evidence["exit"]["quote"]["source"] = "upstox_1min_delayed"
    r = erc.check_trade(t)
    assert r["verdict"] == erc.MET
    assert any("1-minute delayed" in n for n in r["notes"])


def test_a_score_tightened_trail_says_so(eng):
    pos = _open(eng, "TRL.NS")
    pos.peak_price = 118.
    eng.cfg.trailing_stop_pct = -.10
    t = _sell_by_rule(eng, pos, 110.5, score=60.)    # 6.4% off the peak; 0.6 x 10% = 6%
    assert t.reason == "TRAILING_STOP"
    r = erc.check_trade(t)
    assert r["verdict"] == erc.MET
    assert "tightened to 60%" in r["why"]


# ------------------------------------------------- losing Intraday list --
def test_losing_intraday_lists_only_intraday_losers_worst_first_and_deletes_nothing(eng):
    trades = []
    for i, px in enumerate((98.4, 97.0, 99.0, 98.0, 101.5)):     # four losers, one winner
        pos = _open(eng, f"I{i}.NS", mode="intraday")
        trades.append(_sell_by_gate(eng, pos, px, "SQUARE_OFF", "square_off",
                                    de.stamp(NOW), "2026-11-20T09:55:00+00:00"))
    mom = _open(eng, "MOM.NS", mode="nifty200_momentum")
    eng._close(mom.ticker, 90., "OWNER_SELL", NOW)              # a loser, not intraday
    trades.append(eng.portfolio.trades[-1])
    before = [deepcopy(t.to_dict()) for t in trades]

    out = erc.losing_intraday(trades)
    assert out["n_intraday"] == 5 and out["n_losers"] == 4 and out["n_winners"] == 1
    assert [r["ticker"] for r in out["rows"]] == ["I1.NS", "I3.NS", "I0.NS", "I2.NS"]
    assert out["n_worst_half"] == 2
    assert [r["worst_half"] for r in out["rows"]] == [True, True, False, False]
    assert out["total_loss"] == pytest.approx(sum(t.net_pnl for t in trades[:4]))
    assert out["worst_half_loss"] + out["rest_loss"] == pytest.approx(out["total_loss"])
    assert "MOM.NS" not in [r["ticker"] for r in out["rows"]]
    assert [t.to_dict() for t in trades] == before               # nothing touched


def test_an_odd_count_puts_the_middle_trade_in_the_worst_half(eng):
    trades = []
    for i, px in enumerate((99.0, 97.0, 98.0)):
        pos = _open(eng, f"J{i}.NS", mode="intraday")
        trades.append(_sell_by_gate(eng, pos, px, "SQUARE_OFF", "square_off",
                                    de.stamp(NOW), "2026-11-20T09:55:00+00:00"))
    out = erc.losing_intraday(trades)
    assert out["n_worst_half"] == 2
    assert [r["ticker"] for r in out["rows"] if r["worst_half"]] == ["J1.NS", "J2.NS"]


# ------------------------------------------------------------ the page --
def _owner():
    c = TestClient(app)
    r = c.post("/login", data={"email": "owner@sourceborn.in", "password": auth_mod._SEEDED_PWD})
    assert r.status_code == 200
    return c


def _viewer(monkeypatch):
    monkeypatch.setitem(auth_mod.SEEDED_USERS, "viewer@sourceborn.in",
                        {"role": "viewer", "password": "viewer-test-pw", "name": "Viewer"})
    c = TestClient(app)
    assert c.post("/login", data={"email": "viewer@sourceborn.in",
                                  "password": "viewer-test-pw"}).status_code == 200
    return c


@pytest.fixture
def live_book(eng, monkeypatch):
    p = state.portfolio()
    saved = (list(p.trades), dict(p.positions), p.cash, list(p.decision_journal))
    met = _sell_by_rule(eng, _open(eng, "MET.NS"), 94.)
    pos = _open(eng, "WRONG.NS")
    trace = de.exit_decision(pos, _quotes(pos.ticker, 101.), NOW)
    with de.capture(trace):
        check_exit(pos, 101., 80., eng.cfg, NOW)
        eng._close(pos.ticker, 101., "STOP_LOSS", NOW)
    wrong = eng.portfolio.trades[-1]
    ipos = _open(eng, "INTRA.NS", mode="intraday")
    intra = _sell_by_gate(eng, ipos, 97., "SQUARE_OFF", "square_off",
                          de.stamp(NOW), "2026-11-20T09:55:00+00:00")
    p.trades = [met, wrong, intra]
    monkeypatch.setattr(db, "count_pre_mars", lambda coll: 0)
    monkeypatch.setattr(db, "list_trades", lambda *a, **k: [])
    try:
        yield p
    finally:
        p.trades, p.positions, p.cash, p.decision_journal = saved


def test_owner_sees_the_check_and_the_book_does_not_move(live_book, monkeypatch):
    p = live_book
    cash, n, journal = p.cash, len(p.trades), len(p.decision_journal)
    plain = _owner().get("/trades").text
    assert "trade_check_link_marker" in plain and "trade_check_marker" not in plain
    body = html.unescape(_owner().get("/trades?check=1").text)
    assert "trade_check_marker" in body and "intraday_losers_marker" in body
    assert 'data-intraday-loser="INTRA.NS"' in body
    assert 'data-exit-rule-flag="WRONG.NS"' in body
    assert 'data-exit-rule-flag="MET.NS"' not in body
    assert "NOT met" in body
    assert (p.cash, len(p.trades), len(p.decision_journal)) == (cash, n, journal)


def test_a_viewer_gets_neither_the_link_nor_the_check(live_book, monkeypatch):
    vb = _viewer(monkeypatch).get("/trades?check=1").text
    assert "trade_check_marker" not in vb and "trade_check_link_marker" not in vb


def test_a_crash_in_the_check_shows_its_reason_and_keeps_the_page(live_book, monkeypatch):
    def boom(_):
        raise RuntimeError("bad")
    monkeypatch.setattr(erc, "check_all", boom)
    r = _owner().get("/trades?check=1")
    assert r.status_code == 200
    assert "data-trade-check-error" in r.text and "RuntimeError" in r.text
