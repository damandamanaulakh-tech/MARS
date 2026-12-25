"""Rows A20 / A21: the record of every pass, the Run, the evening search, 'Yes, use
this' and Undo, and the page."""
from __future__ import annotations

import json
import random
import time
from dataclasses import fields
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from trading import entry_rules as er
from trading.config import Config
from trading.paper import ClosedTrade, PaperPosition
from web import db, state
from web import new_strategy as ns
from web.tests.test_trade_audit_2026_10_21 import _owner

SEG = "swing"


HALVES = {"tried": 3, **{h: {"wins": 1, "losses": 1, "days": 1} for h in ("older", "newer")}}
CLEAN = {"segment": SEG, "param": "part:quality", "min": 50.0, "max": None}


class Store:
    """The two database calls, in memory."""

    def __init__(self):
        self.docs, self.settings = {}, {}

    def save(self, doc):
        self.docs[doc["_id"]] = doc
        return True

    def load(self, segment, since):
        for k in sorted(self.docs):
            if self.docs[k]["segment"] == segment and k >= since:
                yield self.docs[k]


@pytest.fixture()
def store(monkeypatch):
    s = Store()
    monkeypatch.setattr(db, "save_scan_readings", s.save)
    monkeypatch.setattr(db, "load_scan_readings", s.load)
    monkeypatch.setattr(db, "load_settings", lambda doc_id="default": dict(s.settings.get(doc_id) or {}))
    monkeypatch.setattr(db, "save_settings", lambda o, doc_id="default": s.settings.setdefault(doc_id, {}).update(o) or True)
    ns.LAST.clear()
    ns.UNSAVED.update(on=False, watch=0.0)
    yield s
    ns.LAST.clear()
    ns.UNSAVED.update(on=False, watch=0.0)


@pytest.fixture()
def book(monkeypatch):
    p, cfg = state.portfolio(), state.cfg()
    keep = (dict(p.positions), list(p.trades), list(p.decision_journal), list(cfg.entry_rules), dict(cfg.preset_overrides or {}), cfg.mode)
    p.positions, p.trades[:] = {}, []
    monkeypatch.setattr(p, "save", lambda *a, **k: None)               # on the book itself: the app wraps it there
    yield p
    p.positions, p.trades[:], p.decision_journal[:] = keep[0], keep[1], keep[2]
    cfg.entry_rules, cfg.preset_overrides, cfg.mode = keep[3], keep[4], keep[5]
    cfg.apply_mode_preset()


def _trade(t="TCS.NS", net=1000.0, day="2026-12-01", out=None, hm="04:10", mode=SEG, score=66.0, parts=None, key=None, reason="TAKE_PROFIT", tags=(), entry=True, **kw):
    x = ClosedTrade(ticker=t, qty=10, entry_date=datetime.fromisoformat(f"{day}T{hm}"), exit_date=datetime.fromisoformat(f"{out or day}T09:00"), entry_price=100.0, exit_price=110.0,
                    gross_pnl=net + 10, costs=10.0, net_pnl=net, reason=reason, sector="IT", entry_score=score, reasoning="fixture", mode=mode, tags=list(tags), **kw)
    x.trade_evidence = {"trade_id": key or f"{t}{day}{net}", "entry": {"components": parts or {"quality": 55.0}, "gates": {"score": {"value": score}}} if entry else {"status": "unavailable"}}
    return x


def _keep(rows, at="2026-12-01T03:50:00", mode=SEG, side=False):
    """One pass as the engine hands it over, kept."""
    return ns.capture(SimpleNamespace(pass_readings={"segment": mode, "ts": datetime.fromisoformat(at), "side": side, "floor": 60.0, "rows": {t: er.readings(r) for t, r in rows.items()},
                                                     "out": {t: r["outcome"] for t, r in rows.items() if r["outcome"]}}))


def _row(score=66.0, quality=55.0, outcome="", timing=True, abs_mom=True, **st):
    return {"c": {"quality": quality}, "score": score, "timing": timing, "vol": {"tr": 1.2, "sr": 0.9}, "abs_mom": abs_mom, "structures": {"doji": False, **st}, "multi": None, "outcome": outcome}


# ------------------------------------------------------------- the record --
def test_every_pass_is_kept_small_and_reads_back_the_same(store):
    assert _keep({"TCS.NS": _row(outcome="cash"), "INFY.NS": _row(score=41.0, quality=20.0, doji=True)})
    doc = store.docs["2026-12-01|swing|0920"]                          # 03:50 UTC
    assert (doc["day"], doc["at"], doc["segment"], doc["floor"], doc["n"], doc["side"]) == ("2026-12-01", "09:20", SEG, 60.0, 2, False)
    read, out = ns._open(doc)
    assert read["TCS.NS"] == er.readings(_row()) and read["INFY.NS"]["candle:doji"] == 1.0 and out == {"TCS.NS": "cash"}
    _keep({f"S{i}.NS": _row(score=random.random() * 100, quality=random.random() * 100, **{f"c{k}": random.random() < .1 for k in range(34)}) for i in range(1200)}, at="2026-12-02T03:50:00")
    assert len(store.docs["2026-12-02|swing|0920"]["z"]) < 60_000
    assert _keep({"TCS.NS": _row(outcome="opened")}, mode="intraday", side=True) and store.docs["2026-12-01|intraday|0920s"]["side"]


def test_a_fault_in_the_record_never_reaches_the_scan(store, monkeypatch):
    e = SimpleNamespace(pass_readings={"segment": SEG, "ts": "yesterday", "side": False, "floor": 60.0, "rows": {"A.NS": {"score": 1.0}}, "out": {}})
    assert ns.capture(e) is False and e.pass_readings is None and ns.capture(e) is False and ns.capture(object()) is False
    monkeypatch.setattr(db, "save_scan_readings", lambda doc: 1 / 0)
    assert _keep({"A.NS": _row()}) is False


def test_every_kind_of_pass_is_kept(store, book, monkeypatch):
    """The rotation, the 5-minute pass and the Scan button."""
    import inspect
    from web import scheduler
    src = inspect.getsource(scheduler.start_if_enabled)
    assert 'id="new_strategy"' in src and "hour=18, minute=52" in src
    seen, mine = [], SimpleNamespace(portfolio=book)
    monkeypatch.setattr(ns, "capture", lambda e: seen.append(e))
    monkeypatch.setattr(state, "engine", lambda: mine)
    for name, held in (("is_market_open", True),):
        monkeypatch.setattr(f"trading.calendars.{name}", lambda *a: held)
    result = SimpleNamespace(opened=[], skipped=[], ranked=[], picks=[])
    mine.scan, mine.refresh = (lambda side_pass=False: result), (lambda: None)
    from trading import intraday_recovery as ir
    monkeypatch.setattr(ir, "first_bar_complete", lambda now: True)
    monkeypatch.setattr(ir, "auto_entry_allowed", lambda *a: True)
    monkeypatch.setattr(scheduler, "_degraded_halt", lambda w: False)
    monkeypatch.setattr("web.split_from_upstox.first_of_day", lambda w: None)
    assert scheduler._intraday_side_pass().startswith("scored 0") and seen == [mine]
    from web.routes import scan_routes
    monkeypatch.setattr(scan_routes.threading, "Thread", lambda target, daemon: SimpleNamespace(start=target))
    monkeypatch.setattr("trading.orders.process_open_orders", lambda e: None)
    assert _owner().post("/scan/run", follow_redirects=False).headers["location"].startswith("/scan") and seen == [mine, mine]
    assert "new_strategy.capture(eng)" in inspect.getsource(scheduler._run_category_rotation)


# -------------------------------------------------------- the closed trades --
def test_partial_sales_are_one_trade_and_only_the_apps_own_choices_count(book):
    book.trades[:] = [_trade(net=-900, key="a", out="2026-12-03"), _trade(net=400, key="a", out="2026-12-08"), _trade("INFY.NS", key="b", tags=["owner_pick"]), _trade("SBIN.NS", key="c", reason="OWNER_SELL"),
                      _trade("KEC.NS", key="d", entry=False), _trade("PNB.NS", key="e"), _trade("BHEL.NS", key="f", mode="intraday", reason="SQUARE_OFF"), _trade("HAL.NS", key="g", mode="ocean", tags=["ocean"])]
    held = PaperPosition(ticker="PNB.NS", qty=5, entry_price=100.0, entry_date=datetime(2026, 12, 1), sector="Bank", peak_price=100.0, entry_score=66.0, reasoning="f", stop_price=95.0, target_price=120.0, mode=SEG)
    held.trade_evidence = {"trade_id": "e"}
    book.positions = {"PNB.NS": held}
    got, why = ns.closed_trades(book)
    assert [(t["ticker"], t["net"], t["day"], t["out"], t["at"]) for t in got[SEG]] == [("TCS.NS", -500.0, "2026-12-01", "2026-12-08", "09:40")]
    assert [t["ticker"] for t in got["intraday"]] == ["BHEL.NS"] and why == {"yours or book-wide": 2, "from Ocean": 1, "with no segment on record": 0, "with no buy record": 1, "still partly held": 1}
    assert got[SEG][0]["read"] == {"score": 66.0, "part:quality": 55.0}


def test_a_trade_gets_the_row_of_the_pass_that_bought_it(store, book):
    """Review of 23 Dec: a buy of a 5-minute pass was read from the rotation's row of up to
    45 minutes earlier, with another timing and other candles."""
    for at, quality, side, what in (("03:50", 11.0, False, ""), ("04:35", 33.0, True, "opened"), ("09:00", 22.0, False, "opened"), ("09:10", 44.0, False, "held")):
        _keep({"TCS.NS": _row(score=99.0, quality=quality, doji=True, outcome=what)}, at=f"2026-12-01T{at}:00", side=side)
    parts = {"momentum_1m": 70.0}
    book.trades[:] = [_trade(key="a", hm="04:10", parts=parts), _trade(key="b", hm="04:36", parts=parts), _trade(key="c", hm="09:40", parts=parts), _trade(key="d", hm="04:36", parts=parts, day="2026-12-02")]
    rows = ns.closed_trades(book)[0][SEG]
    assert ns.add_readings(rows, SEG) == 2 and ns.add_readings([], SEG) == 0
    assert [t["read"].get("part:quality") for t in rows] == [None, 33.0, 22.0, None]              # only the pass that opened it, never an older or a later one
    assert rows[1]["read"]["score"] == 66.0 and rows[1]["read"]["candle:doji"] == 1.0            # the buy's own score stays


# ---------------------------------------------------------------- the added --
def _bars(closes, start="2026-10-01", **kw):
    idx = pd.bdate_range(start, periods=len(closes))
    c = np.array(closes, float)
    return pd.DataFrame({"Open": c, "High": c * 1.001, "Low": c * 0.999, "Close": c, "Volume": 1e6, **kw}, index=idx)


def _cfg(mode=SEG):
    c = Config(mode=mode)
    c.apply_mode_preset()
    return c


def test_an_added_stock_is_followed_to_its_stop_target_or_limit_after_charges():
    cfg = _cfg()
    flat = [100.0] * 40
    f = _bars(flat + [100.0, 90.0, 80.0])
    day, out = f.index[40].date().isoformat(), f.index[41].date().isoformat()
    got = ns.follow(f, day, cfg, "TCS.NS")
    qty = int(np.ceil(150000 / (100 * (1 + cfg.slippage_bps / 1e4))))
    assert got["out"] == out and got["net"] < qty * (90 - 100)                                    # a gap below the stop sells at the open, not at the stop
    up = ns.follow(_bars(flat + [100.0, 160.0]), day, cfg, "TCS.NS")
    assert up["out"] == out and up["net"] == pytest.approx(qty * 60, rel=0.02) and up["net"] < qty * 60
    held = ns.follow(_bars(flat + [100.0] * 60), day, cfg, "TCS.NS")
    assert (date.fromisoformat(held["out"]) - date.fromisoformat(day)).days >= cfg.max_hold_days and -700 < held["net"] < 0      # charges and slippage only
    assert ns.follow(_bars(flat + [100.0] * 3), day, cfg, "TCS.NS") == {"ticker": "TCS.NS", "day": day, "open": True}
    assert ns.follow(f, "2020-01-01", cfg, "TCS.NS") is None and ns.follow(f, f.index[3].date().isoformat(), cfg, "TCS.NS") is None


def test_the_rupees_of_an_added_stock_are_after_slippage_and_charges_to_the_paisa():
    from trading import fees
    cfg = _cfg()
    f = _bars([100.0] * 40 + [100.0, 90.0])
    day, out = f.index[40].date(), f.index[41].date()
    buy, sell = 100 * (1 + cfg.slippage_bps / 1e4), 90 * (1 - cfg.slippage_bps / 1e4)
    qty = int(np.ceil(150000 / buy))
    costs = fees.charge(qty, buy, "BUY", "delivery", day, "TCS.NS")["total"] + fees.charge(qty, sell, "SELL", "delivery", out, "TCS.NS", dp=True)["total"]
    assert cfg.slippage_bps > 0 and costs > 100
    assert ns.follow(f, day.isoformat(), cfg, "TCS.NS")["net"] == pytest.approx(qty * (sell - buy) - costs, abs=0.01)


def test_only_the_first_full_pass_of_a_day_adds_and_days_are_indian(store, monkeypatch):
    f = _bars([100.0] * 40 + [100, 90])
    day = f.index[40].date().isoformat()
    for at, t, side in (("03:47:00", "SIDE.NS", True), ("03:50:00", "MORNING.NS", False), ("09:00:00", "NOON.NS", False)):
        _keep({t: _row(score=57.0)}, at=f"{day}T{at}", side=side)
    _hist(monkeypatch, {"MORNING.NS": f, "NOON.NS": f, "SIDE.NS": f})
    got = ns.added(SEG, 55.0, 60.0, [], _cfg(), "2026-01-01", {})
    assert [r["ticker"] for r in got["rows"]] == ["MORNING.NS"] and got["passes"] == 1
    assert ns._ist(datetime(2026, 12, 1, 20, 0)) == "2026-12-02" and ns._hm(datetime(2026, 12, 1, 3, 50)) == "09:20"


def test_a_day_that_touches_both_counts_as_the_stop_and_the_trail_sells():
    cfg = _cfg()
    f = _bars([100.0] * 42)
    f.iloc[41, f.columns.get_loc("High")], f.iloc[41, f.columns.get_loc("Low")] = 200.0, 50.0
    day = f.index[40].date().isoformat()
    assert ns.follow(f, day, cfg, "TCS.NS")["net"] < 0
    g = _bars([100.0] * 41 + [102.0, 98.5])
    assert ns.follow(g, day, cfg, "TCS.NS")["open"]
    cfg.trailing_stop_pct = -0.03
    assert ns.follow(g, day, cfg, "TCS.NS")["out"] == g.index[42].date().isoformat()


def _hist(monkeypatch, frames):
    asked = []
    monkeypatch.setattr(db, "history_docs", lambda names, rows=0, strict=False: strict and asked.append(list(names)) or {n: n for n in names if n in frames})
    monkeypatch.setattr("trading.history_store.records_to_df", lambda doc: frames.get(doc))
    return asked


def test_only_stocks_the_floor_alone_refused_are_added_one_at_a_time(store, monkeypatch):
    f = _bars([100.0] * 40 + [100, 90, 80, 100, 100, 100, 130, 130])
    d = [x.date().isoformat() for x in f.index[40:]]
    rows = {"IN.NS": _row(score=57.0), "LOW.NS": _row(score=54.0), "ABOVE.NS": _row(score=61.0), "TIMING.NS": _row(score=57.0, timing=False), "SIX.NS": _row(score=57.0, abs_mom=False),
            "GATE.NS": _row(score=57.0, outcome="cash"), "HELD.NS": _row(score=57.0, outcome="held"), "LIMIT.NS": _row(score=57.0, quality=10.0), "NOBARS.NS": _row(score=57.0)}
    for day in d[:7]:
        for at in ("03:50:00", "09:00:00"):
            _keep(rows, at=f"{day}T{at}")
    asked = _hist(monkeypatch, {"IN.NS": f})
    limits = [{"segment": SEG, "param": "part:quality", "min": 50, "max": None}]
    got = ns.added(SEG, 55.0, 60.0, limits, _cfg(), "2026-01-01", {})
    assert sorted(asked[0]) == ["IN.NS", "NOBARS.NS"] and got["passes"] == 7 and got["no_bars"] == 1
    assert [(r["day"], r["out"]) for r in got["rows"]] == [(d[0], d[1]), (d[2], d[3]), (d[4], d[6])]      # bought again only after it was sold


def test_a_stock_must_pass_its_own_later_checks_too(store, monkeypatch):
    """The volume spike, where a segment asks for it, and the scan's turnover rule stand
    after the score, so a stock below the floor was never asked."""
    f = _bars([100.0] * 40 + [100, 90])
    day = f.index[40].date().isoformat()
    thin = f.assign(Volume=1000.0)
    cfg = _cfg()
    _keep({"QUIET.NS": _row(score=57.0), "THIN.NS": _row(score=57.0)}, at=f"{day}T03:50:00")
    _hist(monkeypatch, {"QUIET.NS": f, "THIN.NS": thin})
    got = ns.added(SEG, 55.0, 60.0, [], cfg, "2026-01-01", {})
    assert [r["ticker"] for r in got["rows"]] == ["QUIET.NS"] and got["thin"] == 1
    cfg.volume_gate2_block_modes = (SEG,)                                                         # its volume was 0.9 of the 20 days before; the mark is 1.5
    assert not ns.added(SEG, 55.0, 60.0, [], cfg, "2026-01-01", {})["rows"]
    cfg.volume_gate2_ratio = 0.8
    assert len(ns.added(SEG, 55.0, 60.0, [], cfg, "2026-01-01", {})["rows"]) == 1


def test_a_real_buy_the_added_one_would_have_blocked_is_taken_off(store, monkeypatch):
    """Second review: a stock on its way up is bought at the smallest size under the lower
    floor, and the full-size buy two days later could not happen; the Run never said so."""
    f = _bars([100.0] * 40 + [100, 100, 100, 90, 100])
    d = [x.date().isoformat() for x in f.index[40:]]
    _keep({"IN.NS": _row(score=57.0)}, at=f"{d[0]}T03:50:00")
    _hist(monkeypatch, {"IN.NS": f})
    alone = ns.added(SEG, 55.0, 60.0, [], _cfg(), "2026-01-01", {"OTHER.NS": [{"day": d[1], "net": 9e5}]})
    real = {"IN.NS": [{"day": d[2], "net": 90_000.0}, {"day": d[4], "net": 7e5}, {"day": "2026-01-02", "net": 7e5}]}
    got = ns.added(SEG, 55.0, 60.0, [], _cfg(), "2026-01-01", real)
    assert (alone["instead"], got["instead"]) == (0, 1) and got["rows"][0]["net"] == pytest.approx(alone["rows"][0]["net"] - 90_000)


def test_the_run_hands_over_only_real_buys_that_would_still_be_made(store, book, monkeypatch):
    """Third review: an old loser that today's limits refuse, or that this very change
    leaves out, was taken off as well: a loss of Rs 15,531 read as a gain of Rs 74,469."""
    seen = []
    monkeypatch.setattr(ns, "added", lambda *a: seen.append(a[-1]) or {"rows": [], "still_open": 0, "no_bars": 0, "thin": 0, "instead": 0, "passes": 0, "cut": 0})
    book.trades[:] = [_trade(key="a"), _trade(key="b", mode="short", score=75.0, parts={"quality": 70.0}), _trade("INFY.NS", key="c", parts={"quality": 20.0}), _trade("KEC.NS", key="d", mode="short", score=71.0),
                      _trade("OFF.NS", key="e", mode="intraday", score=90.0)]
    monkeypatch.setattr(state.cfg(), "intraday_entries_enabled", False)                          # Intraday buys nothing now, so its old losses are not saved
    handed = lambda **q: ns.run(ns.parse({"ns_segment": SEG, "ns_min0": "55", **q})[0]) and {k: len(v) for k, v in seen.pop().items()}
    assert handed() == {"TCS.NS": 2, "INFY.NS": 1, "KEC.NS": 1}
    assert handed(ns_param1="part:quality", ns_min1="50") == {"TCS.NS": 2, "KEC.NS": 1}                    # left out by this change
    state.cfg().entry_rules = [{"segment": SEG, "param": "part:quality", "min": 50.0, "max": None}, {"segment": "short", "param": "score", "min": 74.0, "max": None}]
    assert handed() == {"TCS.NS": 2}                                                             # refused by limits in use, in either segment
    state.cfg().entry_rules = [{"segment": "short", "param": "part:quality", "min": 60.0, "max": None}]
    assert handed() == {"TCS.NS": 2, "INFY.NS": 1}                                               # on any reading, not the score alone
    _keep({"KEC.NS": _row(outcome="opened"), "TCS.NS": _row()}, mode="short")
    state.cfg().entry_rules = [{"segment": "short", "param": "volume_trend", "min": 1.5, "max": None}]
    assert handed() == {"TCS.NS": 2, "INFY.NS": 1}                                               # also one that only the kept pass holds


def test_your_three_formula_filter_is_asked_when_it_is_on(store, monkeypatch):
    f = _bars([100.0] * 40 + [100, 90])
    day, cfg = f.index[40].date().isoformat(), _cfg()
    rows = {t: {**_row(score=s), "multi": {"rows": {"ash08": {"score": a}}}} for t, s, a in (("LOW.NS", 69.0, 90.0), ("ASH.NS", 72.0, 60.0), ("BOTH.NS", 72.0, 68.0))}
    _keep({**rows, "NONE.NS": _row(score=72.0)}, at=f"{day}T03:50:00")
    _hist(monkeypatch, {t: f for t in (*rows, "NONE.NS")})
    names = lambda: sorted(r["ticker"] for r in ns.added(SEG, 65.0, 75.0, [], cfg, "2026-01-01", {})["rows"])
    assert len(names()) == 4
    cfg.multi_formula_gate = True
    assert names() == ["BOTH.NS", "NONE.NS"]                                                     # a reading it has not refuses nothing, as in the scan


# ------------------------------------------------------------------ the Run --
def _many(edge=4000, n=400, seed=1, **kw):
    rnd, out = random.Random(seed), []
    for i in range(n):
        q = rnd.random() * 100
        out.append(_trade(f"S{i}.NS", net=rnd.gauss(0, 5000) + (edge if q >= 50 else -edge), day=(date(2026, 1, 1) + timedelta(days=i // 4)).isoformat(), key=str(i), parts={"quality": q}, **kw))
    return out


FORM = {"ns_run": "1", "ns_segment": SEG, "ns_param1": "part:quality", "ns_min1": "50"}


def test_the_form():
    spec, error = ns.parse({**FORM, "ns_min0": "58", "ns_max0": "85", "ns_param2": "candle:doji", "ns_max2": "0", "ns_param3": "part:catalyst"})
    assert not error and [(r["param"], r["min"], r["max"]) for r in spec["rules"]] == [("score", 58.0, 85.0), ("part:quality", 50.0, None), ("candle:doji", None, 0.0)]
    for bad, said in (({"ns_segment": "ocean"}, "Choose a segment"), ({**FORM, "ns_min1": "abc"}, "must be a number"), ({**FORM, "ns_min1": "80", "ns_max1": "20"}, "cannot be used"),
                      ({"ns_segment": SEG}, "Change the floor"), ({**FORM, "ns_param1": "shoe"}, "cannot be used"), ({**FORM, "ns_param1": "timing", "ns_min1": "1"}, "cannot be used")):
        spec, error = ns.parse(bad)
        assert spec is None and said in error
    keys = [k for k, _ in ns.choices()]
    assert len(keys) == len(set(keys)) > 45 and "score" not in keys and all(er.clean_rule({"segment": SEG, "param": k, "min": 1 if k.startswith("candle:") else 5}) for k in keys)


def test_run_reads_every_closed_trade_again_and_changes_nothing(store, book):
    book.trades[:] = _many() + [_trade("OLD.NS", key="x", parts={"momentum_1m": 1.0})]
    before = json.dumps([state.cfg().entry_rules, state.cfg().preset_overrides])
    r = ns.run(ns.parse(FORM)[0])
    assert (r["trades"], r["without"], r["skip"]["all"]["n"]) == (401, 1, 400) and r["passed"] and r["changes"] and r["added"] is None
    assert r["skip"]["left_out"]["wins"] > 0 and r["skipped"][0]["net"] <= r["skipped"][-1]["net"] and len(r["skipped"]) == r["skip"]["left_out"]["n"]
    assert before == json.dumps([state.cfg().entry_rules, state.cfg().preset_overrides])


def test_a_lower_floor_must_pass_on_the_stocks_it_adds(store, book, monkeypatch):
    book.trades[:] = _many()
    asked = {}
    monkeypatch.setattr(ns, "added", lambda seg, floor, live, rules, cfg, since, real: asked.update(floor=floor, live=live, rules=rules) or {"rows": asked["rows"], "still_open": 2, "no_bars": 0, "thin": 0, "instead": 0, "passes": 9, "cut": 0})
    form = {"ns_segment": SEG, "ns_min0": "50"}
    asked["rows"] = [{"ticker": "A", "day": t.entry_date.date().isoformat(), "out": t.entry_date.date().isoformat(), "net": t.net_pnl + 1500} for t in _many(edge=0)]
    r = ns.run(ns.parse(form)[0])
    assert asked["floor"] == 50.0 and asked["live"] == r["live_floor"] == 60.0 and r["passed"] and r["skip"]["left_out"]["n"] == 0
    # sixth review: a limit no closed trade has judged came in beside the floor
    for more in ({"ns_max0": "85"}, {"ns_param1": "part:quality", "ns_min1": "0.01"}):
        r = ns.run(ns.parse({**form, **more})[0])
        assert r["added"]["test"]["passed"] and not r["passed"] and r["blind"]["left_out"]["n"] == 0
    asked["rows"] = asked["rows"][:20]
    r = ns.run(ns.parse(form)[0])
    assert not r["passed"] and not r["enough"]
    ns.run(ns.parse({**form, "ns_min0": "65"})[0])
    assert asked["floor"] == 50.0                                                                # a higher floor adds nothing


def test_a_change_that_touches_no_trade_does_not_pass(store, book):
    book.trades[:] = _many()
    r = ns.run(ns.parse({"ns_segment": SEG, "ns_max0": "99"})[0])
    assert not r["changes"] and not r["passed"]


def test_a_lower_floor_for_intraday_cannot_be_tested(store, book, monkeypatch):
    """Its readings come from bars after the day's opening, and only daily bars are kept: a
    market without direction showed a profit of Rs 5 lakh."""
    book.trades[:] = [_trade(f"S{i}.NS", key=str(i), mode="intraday", score=75.0) for i in range(5)]
    monkeypatch.setattr(ns, "added", lambda *a: 1 / 0)
    q = {"ns_run": "1", "ns_segment": "intraday", "ns_min0": "60"}
    r = ns.run(ns.parse(q)[0])
    assert r["cannot"] == "intraday" and r["changes"] and not r["passed"] and r["live_floor"] == 72.0 and ns.use(ns.parse(q)[0]) == (False, "not_passed")
    page = _owner().get("/trades", params=q).text
    assert "cannot be tested for Intraday" in page and "Yes, use this" not in page and "It passes" not in page


def test_a_change_is_judged_on_the_trades_todays_limits_still_let_in(store, book):
    """Losers that a limit in use, or today's floor, refuses already are not saved twice."""
    book.trades[:] = _many()
    cfg = state.cfg()
    cfg.entry_rules = [{"segment": SEG, "param": "part:quality", "min": 50.0, "max": None}]
    r = ns.run(ns.parse(FORM)[0])
    assert not r["changes"] and not r["passed"] and r["already"] > 150 and r["trades"] + r["already"] == 400
    assert not ns.nightly(datetime(2026, 12, 23, 18, 52))["segments"][SEG]["finds"]
    cfg.entry_rules = [{"segment": SEG, "param": "score", "min": 67.0, "max": None}]                # every trade scored 66
    r = ns.run(ns.parse(FORM)[0])
    assert (r["trades"], r["already"], r["live_floor"]) == (0, 400, 67.0) and "400 trade(s) that today" in _owner().get("/trades", params=FORM).text


def test_a_floor_under_the_segments_own_sell_score_is_refused(store, book, monkeypatch):
    """Second review: Swing sells any holding under 45; a floor of 40 passed, and its buys
    were sold at the next check."""
    book.trades[:] = _many()
    monkeypatch.setattr(ns, "added", lambda *a: {"rows": [], "still_open": 0, "no_bars": 0, "thin": 0, "instead": 0, "passes": 0, "cut": 0})
    q = {"ns_run": "1", "ns_segment": SEG, "ns_min0": "44"}
    r = ns.run(ns.parse(q)[0])
    assert r["cannot"] == "sells" and not r["passed"] and "Swing sells any holding whose score falls under 45" in _owner().get("/trades", params=q).text
    assert not ns.run(ns.parse({**q, "ns_min0": "45"})[0])["cannot"]


def test_what_a_lower_floor_does_to_the_other_buys_is_said(store, book, monkeypatch):
    book.trades[:] = _many(score=75.0)
    good = [{"ticker": "A", "day": t.entry_date.date().isoformat(), "out": t.entry_date.date().isoformat(), "net": t.net_pnl + 1500} for t in _many(edge=0)]
    monkeypatch.setattr(ns, "added", lambda *a: {"rows": good, "still_open": 0, "no_bars": 0, "thin": 0, "instead": 3, "passes": 9, "cut": 0})
    c = _owner()
    page = c.get("/trades", params={"ns_run": "1", "ns_segment": SEG, "ns_min0": "57"}).text
    assert "A stock that scores 60 or less is bought at the smallest size" in page and "segments scanned later would have had" in page and "3 real buy(s) of the same stocks could not have happened" in page
    assert "normal size" not in page
    state.cfg().entry_rules = [{"segment": SEG, "param": "score", "min": 70.0, "max": None}]
    page = c.get("/trades", params={"ns_run": "1", "ns_segment": SEG, "ns_min0": "64"}).text
    assert "Stocks above 60 are bought at their normal size, not at the ₹1.5 lakh counted here" in page and "or less is bought at the smallest size" not in page


def test_the_limits_in_use_apply_to_the_added_stocks_as_well(store, book, monkeypatch):
    seen = []
    monkeypatch.setattr(ns, "added", lambda seg, floor, live, rules, cfg, since, real: seen.append((live, [er.words(r) for r in rules])) or {"rows": [], "still_open": 0, "no_bars": 0, "thin": 0, "instead": 0, "passes": 0, "cut": 0})
    state.cfg().entry_rules = [{"segment": SEG, "param": "part:quality", "min": 50.0, "max": None}, {"segment": SEG, "param": "score", "min": 65.0, "max": None}]
    ns.run(ns.parse({"ns_segment": SEG, "ns_min0": "62"})[0])
    assert seen == [(65.0, ["Quality (score part) at least 50", "Score at least 65", "Score at least 62"])]


# ----------------------------------------------------------- the evening search --
def _later(edge, n=400, seed=2):
    """Trades bought after the evening of 23 Dec 2026."""
    out = _many(edge=edge, n=n, seed=seed)
    for i, t in enumerate(out):
        t.entry_date += timedelta(days=360)
        t.exit_date += timedelta(days=360)
        t.trade_evidence["trade_id"] = f"later{i}"
    return out


def test_a_find_waits_for_trades_bought_after_it_was_found(store, book, monkeypatch):
    """Second review: the search meets almost the same trades every evening, so within
    months it was sure to offer a limit that is pure luck."""
    saves, n = [], len(book.decision_journal)
    monkeypatch.setattr(book, "save", lambda *a, **k: saves.append(1))
    book.trades[:] = _many()
    got = ns.nightly(datetime(2026, 12, 23, 18, 52))
    find, = got["segments"][SEG]["finds"]
    assert find["words"].startswith("Quality (score part) at least") and (find["state"], find["since"], find["wins"], find["days"]) == ("waiting", "2026-12-23", 0, 0)
    assert store.settings[ns.DOC]["day"] == "2026-12-23" and [e["action"] for e in book.decision_journal[n:]] == ["NEW_STRATEGY_SUGGESTED"] and saves == [1]
    ns.LAST.clear()
    assert ns.latest()["segments"][SEG]["finds"] and json.dumps(got)                            # after a restart
    ns.nightly(datetime(2026, 12, 24, 18, 52))
    assert saves == [1] and ns.latest()["segments"][SEG]["finds"] == [find]                     # the same find is not said twice, and stays as found
    # the trades that suggested it cannot prove it: no other limit of that kind either
    r = ns.run(ns.parse(FORM)[0])
    assert r["enough"] and r["skip"]["passed"] and not r["passed"] and r["waits"][0]["since"] == "2026-12-23" and ns.use(ns.parse(FORM)[0]) == (False, "not_passed")
    page = _owner().get("/trades", params=FORM).text
    assert 'can be used once it also passes on the trades bought since 2026-12-23, when the search found' in page and "Yes, use this" not in page and "found 2026-12-23, waiting: since then 0 winners" in page
    assert find["words"] in page.replace("&#34;", '"')                                          # it names what it waits for
    # a limit that fails anyway is told so, and never that the search found it
    weak = {**FORM, "ns_min1": "95"}
    r = ns.run(ns.parse(weak)[0])
    assert not r["waits"] and not r["passed"] and "It does not pass" in _owner().get("/trades", params=weak).text


def test_a_lower_floor_does_not_wait_for_a_find_on_higher_scores(store, book, monkeypatch):
    """Third review: later trades are all bought at or above today's floor and can say
    nothing about stocks below it."""
    book.trades[:] = _many()
    good = [{"ticker": "A", "day": t.entry_date.date().isoformat(), "out": t.entry_date.date().isoformat(), "net": t.net_pnl + 1500} for t in _many(edge=0)]
    monkeypatch.setattr(ns, "added", lambda *a: {"rows": good, "still_open": 0, "no_bars": 0, "thin": 0, "instead": 0, "passes": 9, "cut": 0})
    ns.LAST.update(day="2026-12-23", at="18:52", segments={SEG: {"finds": [{"rule": {"segment": SEG, "param": "score", "min": 70.0, "max": None}, "words": "Score at least 70", "since": "2026-12-23", "state": "waiting", "wins": 0, "losses": 0, "days": 0}]}})
    r = ns.run(ns.parse({"ns_segment": SEG, "ns_min0": "57"})[0])
    assert r["passed"] and not r["waits"]
    # and when the stocks it adds lose, that is what is said, not that nothing was left out
    good[:] = [{**x, "net": -abs(x["net"]) if i % 2 else 10.0} for i, x in enumerate(good)]
    r = ns.run(ns.parse({"ns_segment": SEG, "ns_min0": "57"})[0])
    assert r["enough"] and not r["passed"] and r["blind"] is None


def _find(param="part:quality", lo=None, hi=None, state="waiting", since="2026-12-23"):
    rule = {"segment": SEG, "param": param, "min": lo, "max": hi}
    return {"rule": rule, "words": er.words(rule), "since": since, "state": state, "wins": 0, "losses": 0, "days": 0, "left_out": 0, "passed_on": "2027-04-01"}


def test_an_upper_score_limit_waits_even_beside_a_lower_floor(store, book, monkeypatch):
    """Fourth review: the whole score range was let through, not its lower end alone."""
    book.trades[:] = _many()
    for t in book.trades:
        t.entry_score = t.trade_evidence["entry"]["gates"]["score"]["value"] = 100 - 0.4 * t.trade_evidence["entry"]["components"]["quality"]
    good = [{"ticker": "A", "day": t.entry_date.date().isoformat(), "out": t.entry_date.date().isoformat(), "net": t.net_pnl + 1500} for t in _many(edge=0)]
    monkeypatch.setattr(ns, "added", lambda *a: {"rows": good, "still_open": 0, "no_bars": 0, "thin": 0, "instead": 0, "passes": 9, "cut": 0})
    ask = ns.parse({"ns_segment": SEG, "ns_min0": "57", "ns_max0": "80"})[0]
    assert ns.run(ask)["passed"]
    ns.LAST.update(day="2026-12-23", at="18:52", segments={SEG: {"finds": [_find("score", hi=78.0)]}})
    r = ns.run(ask)
    assert not r["passed"] and r["waits"][0]["words"] == "Score at most 78"


def test_a_find_that_passed_is_not_held_back_by_a_newer_one(store, book):
    """Fourth review: after Undo it stood there in green, and could not be used because a
    tighter find on the same end had come up meanwhile."""
    book.trades[:] = _many()
    ns.LAST.update(day="2027-04-02", at="18:52", segments={SEG: {"finds": [_find(lo=50.0, state="passed"), _find(lo=69.0)]}})
    assert ns.run(ns.parse(FORM)[0])["passed"]
    for other in ("45", "69"):
        r = ns.run(ns.parse({**FORM, "ns_min1": other})[0])
        assert r["skip"]["passed"] and not r["passed"] and r["waits"][0]["end"] == f"Quality (score part) at least {other}"


def test_a_find_that_passed_proves_no_other_limit(store, book):
    """Seventh review: with 'at least 50' proved, 'at least 65' was let through, although
    the trades bought since had spoken against it."""
    q = lambda t: t.trade_evidence["entry"]["components"]["quality"]
    book.trades[:] = _many(n=800) + [t for t in _later(4000) if q(t) >= 50]
    ns.LAST.update(day="2027-04-02", at="18:52", segments={SEG: {"finds": [_find(lo=50.0, state="passed")]}})
    r = ns.run(ns.parse({**FORM, "ns_min1": "65"})[0])
    assert r["skip"]["passed"] and not r["passed"] and r["waits"][0]["now"]["state"] == "failed" and r["waits"][0]["now"]["saved"] < 0
    assert ns.run(ns.parse(FORM)[0])["passed"]


def test_each_end_of_a_range_needs_its_own_proof(store, book):
    """Seventh review: typed as one row, the big losers above 80 paid for the end that had
    failed since."""
    late = _later(0)
    for t in late:
        q = t.trade_evidence["entry"]["components"]["quality"]
        t.net_pnl = abs(t.net_pnl) if q < 43.81 else -20000.0 if q > 80 else t.net_pnl
    book.trades[:] = _many(n=1200) + late
    ns.LAST.update(day="2026-12-23", at="18:52", segments={SEG: {"finds": [_find(lo=43.81)]}})
    one = ns.run(ns.parse({**FORM, "ns_min1": "43.81", "ns_max1": "80"})[0])
    two = ns.run(ns.parse({**FORM, "ns_min1": "43.81", "ns_param2": "part:quality", "ns_max2": "80"})[0])
    for r in (one, two):
        assert r["skip"]["passed"] and not r["passed"] and r["waits"][0]["end"] == "Quality (score part) at least 43.81" and r["waits"][0]["now"]["state"] == "failed"


def test_a_limit_that_holds_already_needs_no_proof(store, book, monkeypatch):
    """Seventh review: today's floor, typed again beside a new limit, held the new one back."""
    book.trades[:] = _many()
    for t in book.trades:
        t.entry_score = t.trade_evidence["entry"]["gates"]["score"]["value"] = 100 - 0.4 * t.trade_evidence["entry"]["components"]["quality"]
    ns.LAST.update(day="2026-12-23", at="18:52", segments={SEG: {"finds": [_find("score", lo=65.0)]}})
    assert ns.run(ns.parse({"ns_segment": SEG, "ns_max0": "80"})[0])["passed"] and ns.run(ns.parse({"ns_segment": SEG, "ns_min0": "60", "ns_max0": "80"})[0])["passed"]
    assert ns.run(ns.parse({"ns_segment": SEG, "ns_min0": "60.5", "ns_max0": "80"})[0])["waits"]
    good = [{"ticker": "A", "day": t.entry_date.date().isoformat(), "out": t.entry_date.date().isoformat(), "net": t.net_pnl + 1500} for t in _many(edge=0)]
    monkeypatch.setattr(ns, "added", lambda *a: {"rows": good, "still_open": 0, "no_bars": 0, "thin": 0, "instead": 0, "passes": 9, "cut": 0})
    state.cfg().entry_rules = [{"segment": SEG, "param": "part:quality", "min": 30.0, "max": None}]
    assert ns.run(ns.parse({"ns_segment": SEG, "ns_min0": "50", "ns_param1": "part:quality", "ns_min1": "30"})[0])["passed"]


def test_a_floor_that_was_replaced_hides_no_find(store, book):
    """Fourth review: 75 was replaced by 61, yet a find of 71 rested under it, unseen, and
    was found afresh every evening."""
    find = _find("score", lo=71.0)
    cfg = ns.segment_cfg(SEG)
    used = lambda *floors: (setattr(cfg, "entry_rules", [{"segment": SEG, "param": "score", "min": float(f), "max": None} for f in floors]), ns._finds([find], cfg)[0]["used"])[1]
    assert not used(75, 61) and used(61, 75) and used(71) and not used()
    cfg.min_score_to_enter = 72.0
    assert used()                                                                                # raised in Settings: it does the work


def test_no_trade_left_out_in_a_half_is_not_a_failure(store, book):
    """Fourth review: the limit had been in use and kept those trades away itself."""
    book.trades[:] = _many() + [t for t in _later(4000, n=800) if t.trade_evidence["entry"]["components"]["quality"] >= 50]
    r = ns.run(ns.parse(FORM)[0])
    assert r["enough"] and (r["blind"]["half"], r["blind"]["left_out"]["n"]) == ("newer", 0) and not r["passed"]
    page = _owner().get("/trades", params=FORM).text
    assert "Cannot tell: in the newer half this change would have left out no trade(s), and they do not show that it helps; fewer than 10 prove nothing" in page and "It does not pass" not in page
    assert ">cannot tell</span>" in page and ">fails</span>" not in page
    # one trade is no evidence either
    book.trades[-1].trade_evidence["entry"]["components"]["quality"] = 20.0
    book.trades[-1].net_pnl = 522.0
    r = ns.run(ns.parse(FORM)[0])
    assert r["blind"]["left_out"]["n"] == 1 and "would have left out only 1 trade(s)" in _owner().get("/trades", params=FORM).text


def test_a_change_that_did_fail_is_told_so(store, book, monkeypatch):
    """Fifth review: 'Cannot tell' covered the losing half, or the losing stocks it adds."""
    late = [t for t in _later(4000, n=800) if t.trade_evidence["entry"]["components"]["quality"] >= 50]
    book.trades[:] = _many(edge=-4000) + late                                                    # what it leaves out in the older half made money
    r = ns.run(ns.parse(FORM)[0])
    assert r["enough"] and not r["passed"] and r["blind"] is None and "It does not pass" in _owner().get("/trades", params=FORM).text
    book.trades[:] = _many() + late
    lost = [{"ticker": "A", "day": t.entry_date.date().isoformat(), "out": t.entry_date.date().isoformat(), "net": -900.0 if i % 2 else 10.0} for i, t in enumerate(_many(edge=0))]
    monkeypatch.setattr(ns, "added", lambda *a: {"rows": lost, "still_open": 0, "no_bars": 0, "thin": 0, "instead": 0, "passes": 9, "cut": 0})
    r = ns.run(ns.parse({**FORM, "ns_min0": "57"})[0])
    assert r["enough"] and not r["passed"] and r["blind"] is None


def test_an_evening_without_a_database_touches_nothing(store, book, monkeypatch):
    """Fourth review: it put an empty record in memory, and the next evening wrote that over
    the finds that had waited for weeks."""
    book.trades[:] = _many()
    ns.nightly(datetime(2026, 12, 23, 18, 52))
    kept, n = json.dumps(store.settings[ns.DOC]), len(book.decision_journal)
    ns.LAST.clear()
    monkeypatch.setattr(db, "mongo_expected", lambda: True)
    monkeypatch.setattr(db, "is_connected", lambda: False)
    with pytest.raises(RuntimeError, match="no database"):
        ns.nightly(datetime(2026, 12, 24, 18, 52))
    # connected, but the record is refused: the stored one stands and nothing is said
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": dict(store.settings.get(doc_id) or {}))
    monkeypatch.setattr(db, "save_settings", lambda o, doc_id="default": False)
    book.trades[:] = _many() + _later(4000)
    ns.nightly(datetime(2027, 4, 1, 18, 52))
    assert json.dumps(store.settings[ns.DOC]) == kept and len(book.decision_journal) == n and ns.latest()["day"] == "2026-12-23"


def test_a_tighter_find_is_judged_while_a_looser_limit_is_in_use(store, book):
    """Third review: it was thrown away and found afresh every evening, so it never got a
    verdict, filled the journal and blocked the owner's own Run for ever."""
    cfg = state.cfg()
    cfg.entry_rules = [{"segment": SEG, "param": "part:quality", "min": 20.0, "max": None}]
    old, n = _many(), len(book.decision_journal)
    book.trades[:] = old
    find, = ns.nightly(datetime(2026, 12, 23, 18, 52))["segments"][SEG]["finds"]
    assert find["rule"]["min"] > 20 and not find["used"]
    ns.LAST.clear()                                                                              # and through a restart
    book.trades[:] = old + _later(4000)[:100]
    one, = ns.nightly(datetime(2027, 1, 20, 18, 52))["segments"][SEG]["finds"]
    assert (one["since"], one["state"], one["rule"]) == ("2026-12-23", "waiting", find["rule"]) and one["days"] == 25
    book.trades[:] = old + _later(4000)
    assert ns.nightly(datetime(2027, 4, 1, 18, 52))["segments"][SEG]["finds"][0]["state"] == "passed"
    assert [e["action"] for e in book.decision_journal[n:]] == ["NEW_STRATEGY_SUGGESTED", "NEW_STRATEGY_FOUND"]


def test_a_failed_read_does_not_erase_the_finds(store, book, monkeypatch):
    book.trades[:] = _many()
    ns.nightly(datetime(2026, 12, 23, 18, 52))
    kept = json.dumps(store.settings[ns.DOC])
    ns.LAST.clear()
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": 1 / 0 if doc_id == ns.DOC else {})
    with pytest.raises(ZeroDivisionError):
        ns.nightly(datetime(2027, 1, 21, 18, 52))
    assert json.dumps(store.settings[ns.DOC]) == kept


def test_no_find_waits_for_intraday_while_its_buying_is_off(store, book):
    """Third review: Intraday has bought nothing since 1 December, so a find would wait for ever."""
    book.trades[:] = _many(mode="intraday", score=80.0)
    q = {**FORM, "ns_segment": "intraday"}
    cfg = state.cfg()
    was = cfg.intraday_entries_enabled
    try:
        cfg.intraday_entries_enabled = True
        assert ns.nightly(datetime(2026, 12, 23, 18, 52))["segments"]["intraday"]["finds"] and not ns.run(ns.parse(q)[0])["passed"]
        cfg.intraday_entries_enabled = False
        # switching off is no way round the wait: the find stands still and goes on afterwards
        assert ns.run(ns.parse(q)[0])["waits"] and not ns.run(ns.parse(q)[0])["passed"]
        said = "Intraday buying is off, so no later trade could prove a find"
        page = _owner().get("/trades").text
        assert "waiting: Intraday buying is off, so it stands still" in page and "waiting: since then" not in page and said not in page
        assert ns.nightly(datetime(2026, 12, 24, 18, 52))["segments"]["intraday"]["finds"][0]["state"] == "waiting"      # it goes on when buying does
        store.settings.clear(), ns.LAST.clear()
        got = ns.nightly(datetime(2026, 12, 23, 18, 52))["segments"]["intraday"]
        assert got["tried"] > 0 and got["finds"] == [] and ns.run(ns.parse(q)[0])["passed"]
        assert said in _owner().get("/trades").text
    finally:
        cfg.intraday_entries_enabled = was


@pytest.mark.parametrize("edge,end,action", [(4000, "passed", "NEW_STRATEGY_FOUND"), (0, "dropped", "NEW_STRATEGY_DROPPED")])
def test_a_find_is_judged_once_on_the_new_trades(store, book, edge, end, action):
    old = _many()
    book.trades[:] = old
    ns.nightly(datetime(2026, 12, 23, 18, 52))
    book.trades[:] = old + _later(edge)[:100]                                                   # 25 days: too few to tell
    ns.nightly(datetime(2027, 1, 20, 18, 52))
    one, = ns.latest()["segments"][SEG]["finds"]
    assert one["state"] == "waiting" and one["days"] == 25 and one["wins"] + one["losses"] == 100
    book.trades[:] = old + _later(edge)
    n = len(book.decision_journal)
    got = ns.nightly(datetime(2027, 4, 1, 18, 52))["segments"][SEG]["finds"]
    assert [e["action"] for e in book.decision_journal[n:]][:1] == [action] and [f["state"] for f in got if f["since"] == "2026-12-23"] == [end]
    if end == "dropped":
        assert "does not hold on the trades bought since it was found. Nothing changed." in book.decision_journal[n]["why"]
        assert "found 2026-12-23" not in _owner().get("/trades").text
    else:
        page = _owner().get("/trades", params={**FORM, "ns_min1": f"{got[0]['rule']['min']}"}).text
        assert "found 2026-12-23; passed on 2027-04-01, on the 400 trades bought in between" in page and "Yes, use this" in page
        # in use it rests, and after Undo it is there again, passed
        first = {k: v for k, v in got[0].items() if k != "used"}
        state.cfg().entry_rules = [{**got[0]["rule"], "segment": SEG, "id": "u"}]
        kept = ns.nightly(datetime(2027, 4, 2, 18, 52))["segments"][SEG]["finds"]
        assert [f["used"] for f in kept if f["since"] == "2026-12-23"] == [True] and "passed on 2027-04-01" not in _owner().get("/trades").text
        store.settings["default"] = {"entry_rules": list(state.cfg().entry_rules)}
        assert ns.undo("u")[0] and "passed on 2027-04-01" in _owner().get("/trades").text
        again, = [f for f in ns.nightly(datetime(2027, 4, 3, 18, 52))["segments"][SEG]["finds"] if f["since"] == "2026-12-23"]
        assert {k: v for k, v in again.items() if k != "used"} == first


def test_a_dropped_find_still_holds_its_end_until_later_trades_speak(store, book):
    """Sixth review: the evening a suggestion was dropped, the page offered that very limit
    with 'Yes, use this', on the trades that had suggested it."""
    book.trades[:] = _many()
    gone = {**_find(lo=43.81, state="dropped"), "why": "later"}
    zero = {"wins": 0, "losses": 0, "days": 0}
    ns.LAST.update(day="2027-04-02", at="18:52", segments={SEG: {"finds": [gone], "tried": 0, "older": zero, "newer": zero}})
    r = ns.run(ns.parse(FORM)[0])
    assert r["skip"]["passed"] and not r["passed"] and r["waits"][0]["since"] == "2026-12-23"
    assert "So far 0 winners" in _owner().get("/trades", params=FORM).text
    # the trades bought since decide, on the limit that is asked for
    book.trades[:] = _many(n=800) + _later(-4000)[:200]
    r = ns.run(ns.parse(FORM)[0])
    assert r["skip"]["passed"] and not r["passed"] and r["waits"][0]["now"]["state"] == "failed" and "On those it does not pass so far" in _owner().get("/trades", params=FORM).text
    book.trades[:] = _many() + _later(4000)
    r = ns.run(ns.parse(FORM)[0])
    assert r["passed"] and not r["waits"]
    gone["rule"]["min"] = 1.0                                                                    # that limit would leave out next to nothing: yours is judged
    assert ns.use(ns.parse(FORM)[0]) == (True, "used")


def test_a_looser_limit_beside_one_in_use_is_not_stored(store, book):
    """Eighth review: it was neither tested nor shown as such, and held once the tighter one
    was undone."""
    book.trades[:] = _many(n=800)
    for i, t in enumerate(book.trades):
        m = t.trade_evidence["entry"]["components"]["momentum"] = float(i * 37 % 100)
        t.net_pnl += 6000 if m >= 45 else -6000
    state.cfg().entry_rules = [{"segment": SEG, "param": "part:quality", "min": 55.0, "max": None, "id": "tight"}]
    store.settings["default"] = {"entry_rules": list(state.cfg().entry_rules)}
    form = {"ns_run": "1", "ns_segment": SEG, "ns_param1": "part:quality", "ns_min1": "40", "ns_param2": "part:momentum", "ns_min2": "45"}
    r = ns.run(ns.parse(form)[0])
    assert r["words"] == ["Momentum (score part) at least 45"] and r["passed"] and ns.use(ns.parse(form)[0]) == (True, "used")
    assert ns.undo("tight")[0] and [(x["param"], x["min"]) for x in state.cfg().entry_rules] == [("part:momentum", 45.0)]
    # nothing new at all: said so, and not "it does not pass"
    again = {"ns_segment": SEG, "ns_param1": "part:momentum", "ns_min1": "30"}
    assert not ns.run(ns.parse(again)[0])["changes"] and ns.use(ns.parse(again)[0]) == (False, "already")


def test_a_run_that_cannot_read_the_suggestions_lets_nothing_through(store, book, monkeypatch):
    book.trades[:] = _many()
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": 1 / 0 if doc_id == ns.DOC else {})
    assert ns.use(ns.parse(FORM)[0]) == (False, "unread") and not state.cfg().entry_rules
    # ninth review: nor when the database is lost while the Run is read
    monkeypatch.setattr(db, "is_connected", lambda: False)
    assert ns.run(ns.parse(FORM)[0])["passed"]                       # no database configured: this copy's own record is all there is
    ns.LAST.clear()
    monkeypatch.setattr(db, "mongo_expected", lambda: True)
    with pytest.raises(ZeroDivisionError):
        ns.run(ns.parse(FORM)[0])
    assert "This could not be worked out just now" in _owner().get("/trades", params=FORM).text


def test_the_newest_suggestion_is_the_one_named_and_every_end_is_listed(store, book):
    book.trades[:] = _many(n=800)
    for t in book.trades:
        if t.trade_evidence["entry"]["components"]["quality"] > 85:
            t.net_pnl = -9000.0
    zero = {"wins": 0, "losses": 0, "days": 0}
    ns.LAST.update(day="2027-04-02", at="18:52", segments={SEG: {"tried": 0, "older": zero, "newer": zero, "finds": [_find(lo=60.0, since="2027-03-25"), {**_find(lo=43.81, state="dropped"), "why": "later"}, _find(hi=80.0)]}})
    form = {**FORM, "ns_max1": "85"}
    r = ns.run(ns.parse(form)[0])
    assert [(w["end"][-11:], w["since"]) for w in r["waits"]] == [("at least 50", "2027-03-25"), (" at most 85", "2026-12-23")] and not r["passed"]
    page = _owner().get("/trades", params=form).text
    assert "bought since 2027-03-25" in page and "bought since 2026-12-23" in page


def test_a_find_dropped_and_replaced_in_one_evening_is_said(store, book):
    """Seventh review: the new find took its place before the journal was written."""
    book.trades[:], n = _many(), len(book.decision_journal)
    ns.LAST.update(day="2025-12-31", at="18:52", segments={SEG: {"finds": [_find(lo=95.0, since="2025-12-31")]}})
    ns.nightly(datetime(2026, 12, 23, 18, 52))
    assert [(e["action"], e["find"]["rule"]["min"]) for e in book.decision_journal[n:]] == [("NEW_STRATEGY_DROPPED", 95.0), ("NEW_STRATEGY_SUGGESTED", 43.81)]


def test_a_find_at_rest_still_holds_its_end(store, book):
    """Its trades suggested it; they prove a still tighter limit no better."""
    book.trades[:] = _many(n=1400, edge=9000)
    for i, t in enumerate(book.trades):
        t.entry_date = t.exit_date = datetime(2026, 1, 1, 4, 10) + timedelta(days=i // 4)
    state.cfg().entry_rules = [{"segment": SEG, "param": "part:quality", "min": 45.0, "max": None}]
    ns.LAST.update(day="2026-12-23", at="18:52", segments={SEG: {"finds": [_find(lo=43.81)]}})
    r = ns.run(ns.parse(FORM)[0])
    assert r["skip"]["passed"] and not r["passed"] and r["waits"][0]["since"] == "2026-12-23"


# --------------------------------------------------------- use this, and Undo --
@pytest.fixture()
def swing(store, book):
    """The app in Swing, 400 trades that scored 70, and a stop typed for another segment."""
    cfg = state.cfg()
    cfg.mode, cfg.entry_rules, cfg.preset_overrides = SEG, [], {"short": {"stop_loss_pct": -0.04}}
    cfg.apply_mode_preset()
    book.trades[:] = _many(score=70.0)
    return cfg


def swing_trades():
    return state.portfolio().trades


def _use(**q):
    return ns.use(ns.parse({"ns_segment": SEG, **q})[0])


def test_yes_use_this_and_undo(store, book, swing):
    cfg, n = swing, len(book.decision_journal)
    assert _use(**FORM, ns_min0="65") == (True, "used") and er.floor_of(cfg) == 65.0
    assert cfg.min_score_to_enter == 60.0 and cfg.preset_overrides == {"short": {"stop_loss_pct": -0.04}}            # the floor the size is counted from stays
    assert [(r["words"], r["takes"]) for r in ns.in_use()] == [("Score at least 65", ["Quality (score part) at least 50"]), ("Quality (score part) at least 50", ["Score at least 65"])] and store.settings["default"] == {"entry_rules": cfg.entry_rules}
    line = book.decision_journal[-1]
    assert (line["action"], line["floor_before"], line["floor_now"], line["settings_saved"]) == ("NEW_STRATEGY_IN_USE", 60.0, 65.0, True) and line["test"]["skip"]["passed"]
    key = cfg.entry_rules[0]["id"]
    assert ns.undo("other") == (False, "gone") and ns.undo(key) == (True, "undone_more")
    assert cfg.entry_rules == [] and er.floor_of(cfg) == 60.0 and "with the other limits that were put to use together" in _owner().get("/trades?ns_said=undone_more").text
    assert [e["action"] for e in book.decision_journal[n:]] == ["NEW_STRATEGY_IN_USE", "NEW_STRATEGY_UNDONE"] and ns.undo(key) == (False, "gone")


def test_undo_takes_back_only_its_own_limit(store, swing):
    for q in (FORM, {"ns_param1": "part:momentum_1m", "ns_max1": "50"}):
        swing.entry_rules = swing.entry_rules + [{**ns.parse({**q, "ns_segment": SEG})[0]["rules"][0], "id": q["ns_param1"]}]
    store.settings["default"] = {"entry_rules": list(swing.entry_rules)}
    assert ns.undo("part:quality")[0] and [r["id"] for r in swing.entry_rules] == ["part:momentum_1m"]


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_two_floors_undone_in_any_order_leave_your_own(store, swing, order):
    """Review: 70 used, then 72; undoing 70 and then 72 left a floor of 70 with nothing listed."""
    swing.entry_rules = [{"segment": SEG, "param": "score", "min": x, "max": None, "id": str(i)} for i, x in enumerate((70.0, 72.0))]
    assert er.floor_of(swing) == 72.0 and [r["replaced"] for r in ns.in_use()] == [70.0, None]
    page = _owner().get("/trades").text
    assert "a later floor is used instead" in page and "(floor now 72)" in page
    ns.undo(str(order[0]))
    assert er.floor_of(swing) == (72.0 if order[0] == 0 else 70.0)
    ns.undo(str(order[1]))
    assert er.floor_of(swing) == 60.0 and ns.in_use() == [] and "None in use" in _owner().get("/trades").text


def test_undo_of_a_limit_ends_the_lower_floor_tested_with_it(store, book, swing, monkeypatch):
    """Ninth review: 57 beside 'quality at least 55' passed; undoing the 55 let in stocks of
    any quality, and 57 alone fails."""
    monkeypatch.setattr(ns, "added", lambda seg, floor, live, rules, cfg, since, real: {"rows": [
        {"ticker": "A", "day": t.entry_date.date().isoformat(), "out": t.entry_date.date().isoformat(), "net": t.net_pnl + 1500} for t in _many(edge=0)], "still_open": 0, "no_bars": 0, "thin": 0, "instead": 0, "passes": 9, "cut": 0})
    swing.entry_rules = [{"segment": SEG, "param": "part:quality", "min": 55.0, "max": None, "id": "first"}]
    store.settings["default"] = {"entry_rules": list(swing.entry_rules)}
    assert _use(ns_min0="57", ns_param1="part:quality", ns_min1="55") == (True, "used") and er.floor_of(swing) == 57.0
    assert [(r["words"], r["takes"]) for r in ns.in_use()] == [("Quality (score part) at least 55", ["Score at least 57"]), ("Score at least 57", [])]
    c, warning = _owner(), "Undo also ends &#34;Score at least 57&#34;, which was tested together with this limit."
    assert all(c.get(page).text.count(warning.replace("&#34;", '"')) == 1 for page in ("/trades", "/den"))
    r = c.post("/trades/new-strategy/undo", data={"id": "first"}, follow_redirects=False)
    assert r.headers["location"] == "/trades?ns_said=undone_floor#new-strategy" and swing.entry_rules == [] == store.settings["default"]["entry_rules"] and er.floor_of(swing) == 60.0
    line = book.decision_journal[-1]
    assert line["ended_with_it"] == ["Score at least 57"] and "Quality (score part) at least 55; Score at least 57 - no longer used" in line["why"]
    assert "Undone, and the lower floor with it" in c.get("/trades?ns_said=undone_floor").text
    # two limits of one click, and a lower floor of a later one
    swing.entry_rules = [{"segment": SEG, "param": "part:quality", "min": 55.0, "max": None, "id": "two"}, {"segment": SEG, "param": "volume_trend", "min": 1.0, "max": None, "id": "two"},
                         {"segment": SEG, "param": "score", "min": 57.0, "max": None, "id": "floor"}]
    store.settings["default"] = {"entry_rules": list(swing.entry_rules)}
    r = c.post("/trades/new-strategy/undo", data={"id": "two"}, follow_redirects=False)
    assert r.headers["location"] == "/trades?ns_said=undone_both#new-strategy" and swing.entry_rules == []
    assert "with a lower floor that was tested together with them. The next scan" in c.get("/trades?ns_said=undone_both").text
    # the floor alone: the limit stays, and nothing is said of a floor
    swing.entry_rules = [{"segment": SEG, "param": "part:quality", "min": 55.0, "max": None, "id": "first"}, {"segment": SEG, "param": "score", "min": 57.0, "max": None, "id": "floor"}]
    store.settings["default"] = {"entry_rules": list(swing.entry_rules)}
    assert ns.undo("floor") == (True, "undone") and [x["id"] for x in swing.entry_rules] == ["first"] and "ended_with_it" not in book.decision_journal[-1]


def test_an_undo_while_the_run_is_read_stops_the_use(store, swing, monkeypatch):
    swing.entry_rules = [{"segment": SEG, "param": "part:momentum", "min": 1.0, "max": None, "id": "first"}, {"segment": "short", "param": "score", "min": 71.0, "max": None, "id": "elsewhere"}]
    store.settings["default"] = {"entry_rules": list(swing.entry_rules)}
    real = ns.run
    def undone_meanwhile(spec, key="first"):
        out = real(spec)
        ns.undo(key)
        return out
    monkeypatch.setattr(ns, "run", undone_meanwhile)
    assert _use(**FORM) == (False, "changed") and [r["id"] for r in swing.entry_rules] == ["elsewhere"]
    assert "Not used: the limits in use or your settings changed" in _owner().get("/trades?ns_said=changed").text
    monkeypatch.setattr(ns, "run", lambda spec: undone_meanwhile(spec, "elsewhere"))            # another segment's limit does not matter
    assert _use(**FORM) == (True, "used")
    # undone by another copy of the app, around a restart: this one learns of it too
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": dict(store.settings.get(doc_id) or {}))
    monkeypatch.setattr(ns, "run", lambda spec: (real(spec), store.settings.update(default={"entry_rules": []}))[0])
    swing.entry_rules = [{"segment": SEG, "param": "part:momentum", "min": 1.0, "max": None, "id": "first"}]
    assert _use(**FORM) == (False, "changed") and swing.entry_rules == []


def test_a_change_tested_without_a_stored_limit_is_not_used(store, book, swing, monkeypatch):
    """Tenth review: a start-up that could not read the settings has none in memory. 65 was
    then tested as a raise from 60 while 70 was stored, and brought the floor down to 65."""
    kept = {"segment": SEG, "param": "score", "min": 70.0, "max": None, "id": "kept"}
    for t in book.trades:
        t.trade_evidence["entry"]["gates"]["score"]["value"] = 60.0 + t.trade_evidence["entry"]["components"]["quality"] / 10
    store.settings["default"] = {"entry_rules": [kept]}
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": dict(store.settings.get(doc_id) or {}))
    form = {"ns_min0": "65"}
    assert ns.run(ns.parse({"ns_segment": SEG, **form})[0])["passed"]
    assert _use(**form) == (False, "changed") and swing.entry_rules == [kept] == store.settings["default"]["entry_rules"]
    asked = []                                              # now it is tested as what it is: a lower floor
    monkeypatch.setattr(ns, "added", lambda seg, floor, live, *a: asked.append((floor, live)) or {"rows": [], "still_open": 0, "no_bars": 0, "thin": 0, "instead": 0, "passes": 0, "cut": 0})
    assert _use(**form) == (False, "not_passed") and asked == [(65.0, 70.0)]
    # eleventh review: what a lower floor adds is weighed against the other segments' real buys, and so against their limits
    short = {"segment": "short", "param": "part:quality", "min": 40.0, "max": None, "id": "short"}
    rows = [{"ticker": "A", "day": t.entry_date.date().isoformat(), "out": t.entry_date.date().isoformat(), "net": t.net_pnl + 1500} for t in _many(edge=0)]
    monkeypatch.setattr(ns, "added", lambda *a: {"rows": rows, "still_open": 0, "no_bars": 0, "thin": 0, "instead": 0, "passes": 9, "cut": 0})
    for stored, answer in (([short], (False, "changed")), ([], (True, "used"))):
        swing.entry_rules, store.settings["default"] = [], {"entry_rules": stored}
        assert _use(ns_min0="57") == answer
    swing.entry_rules, store.settings["default"] = [], {"entry_rules": [short]}
    assert _use(**FORM) == (True, "used") and [r["id"] == "short" for r in swing.entry_rules] == [True, False]        # a limit is not
    # two pages at once: the one that comes second is tested again
    swing.entry_rules, store.settings["default"] = [], {"entry_rules": []}
    real, other = ns.run, {**ns.parse(FORM)[0]["rules"][0], "id": "tab"}
    monkeypatch.setattr(ns, "run", lambda spec: (real(spec), store.settings.update(default={"entry_rules": [other]}))[0])
    assert _use(**form) == (False, "changed") and swing.entry_rules == [other]


def test_already_in_use_is_said_only_of_what_is_in_use(store, swing):
    """Ninth review: two pages open on related readings; the second click was told its limit
    was in use, and it was not."""
    for t in swing_trades():
        t.trade_evidence["entry"]["components"]["momentum"] = t.trade_evidence["entry"]["components"]["quality"]
    second = {"ns_param1": "part:momentum", "ns_min1": "50"}
    assert ns.run(ns.parse({"ns_segment": SEG, **second})[0])["passed"] and _use(**FORM) == (True, "used")
    assert _use(**second) == (False, "not_passed") and _use(**FORM) == (False, "already")


def test_the_same_change_twice_is_used_once(store, swing):
    assert _use(**FORM) == (True, "used") and _use(**FORM) == (False, "already") and len(swing.entry_rules) == 1
    assert "already in use" in _owner().get("/trades?ns_said=already").text
    # the second of two clicks waits for the first
    one, swing.entry_rules, first = list(swing.entry_rules), [], True
    real = ns.run

    def slow(spec):
        got = real(spec)
        swing.entry_rules = one
        return got

    ns.run = slow
    try:
        assert _use(**FORM) == (False, "already") and len(swing.entry_rules) == 1
    finally:
        ns.run = real


def test_every_screen_shows_the_floor_in_force(store, book, swing):
    from web import market_panels, stock_card
    from web.routes import den_routes
    swing.entry_rules = [{"segment": SEG, "param": "score", "min": 57.0, "max": None}]
    c = _owner()
    assert "(floor now 57)" in c.get("/trades").text
    assert next(r["floor"] for r in den_routes._category_rows(swing) if r["key"] == SEG) == 57.0
    card = stock_card.build("ABC.NS", _bars([100.0] * 60), book, swing, ns.segment_cfg)
    assert next(r["buy_mark"] for r in card["segments"] if r["mode"] == SEG) == 57.0
    assert den_routes._draft_cfg(swing, den_routes._live_draft(swing)).entry_rules == []            # a what-if in the Den stands alone
    assert market_panels.watch_marks(SimpleNamespace(scan_matrix={}), swing)[0] == 57.0
    assert ns.segment_cfg(SEG).min_score_to_enter == 60.0


def test_a_replaced_range_shows_the_half_that_still_holds(store, swing):
    swing.entry_rules = [{"segment": SEG, "param": "score", "min": 60.0, "max": 80.0, "id": "a"}, {"segment": SEG, "param": "score", "min": 65.0, "max": None, "id": "b"}]
    assert [(r["words"], r["replaced"]) for r in ns.in_use()] == [("Score at most 80", 60.0), ("Score at least 65", None)]
    assert "its floor of 60 gave way to a later one" in _owner().get("/trades").text


def test_the_slots_card_counts_only_stocks_the_scan_buys():
    from trading.slots import slot_view
    cfg = _cfg()
    picks = [{"ticker": f"P{s}.NS", "score": float(s)} for s in (90, 80, 70, 61)]
    count = lambda: slot_view(SimpleNamespace(cash=5e7, positions={}), cfg, picks=picks, category=SEG).slots_by_cash
    assert count() == 4
    cfg.entry_rules = [{"segment": SEG, "param": "score", "min": 75.0, "max": None}]
    assert count() == 2
    cfg.entry_rules = [{"segment": "short", "param": "score", "min": 75.0, "max": None}]
    assert count() == 4
    # the app rests in Momentum (floor 62) and shows a Swing pass with a lower floor in use
    rest = _cfg("nifty200_momentum")
    rest.entry_rules, picks[:] = [{"segment": SEG, "param": "score", "min": 57.0, "max": None}], [{"ticker": f"Q{s}.NS", "score": float(s)} for s in (90, 80, 59, 58, 57, 56)]
    assert slot_view(SimpleNamespace(cash=5e7, positions={}), rest, picks=picks, category=SEG).slots_by_cash == 5 and rest.mode == "nifty200_momentum"


def test_the_dashboard_and_the_den_say_what_a_lower_floor_does(store, swing):
    from web.market_panels import horizons_panel
    c = _owner()
    assert "sizes ZERO, so the buy needs score" in c.get("/den").text
    swing.entry_rules = [{"segment": "nifty200_momentum", "param": "score", "min": 57.0, "max": None}]
    assert {r["key"]: r["floor"] for r in horizons_panel()}["nifty200_momentum"] == 57.0 and {r["key"]: r["floor"] for r in horizons_panel()}[SEG] == 60.0
    den = c.get("/den").text
    assert "from it up to your own floor of 62.0 a buy opens at the smallest size" in den and "sizes ZERO, so the buy needs score" not in den


def test_the_reset_ends_the_limits_too(store, swing, monkeypatch):
    monkeypatch.setattr(state, "reload_config", lambda: None)
    saves = []
    monkeypatch.setattr(state.portfolio(), "save", lambda: saves.append(1))
    monkeypatch.setattr(state.portfolio(), "sync_capital", lambda cfg: False)
    keep = {k: getattr(swing, k) for k in swing.__dataclass_fields__}
    swing.entry_rules = [{"segment": SEG, "param": "part:quality", "min": 50.0, "max": None, "id": "a"}]
    try:
        r = _owner().post("/settings/reset", follow_redirects=False)
        assert "saved=reset" in r.headers["location"] and swing.entry_rules == [] and store.settings["default"]["entry_rules"] == []
        line = state.portfolio().decision_journal[-1]
        assert line["action"] == "NEW_STRATEGY_RESET" and "Swing" in line["why"] and "Quality" in line["why"] and "at least 50" in line["why"] and saves
        assert "did not confirm" not in line["why"]
        swing.entry_rules = [{"segment": SEG, "param": "part:quality", "min": 50.0, "max": None, "id": "a"}]
        with monkeypatch.context() as m:
            m.setattr("web.routes.settings_routes._settings_stored", lambda o: False)
            _owner().post("/settings/reset", follow_redirects=False)
        assert "did not confirm it yet; the app tries again every minute" in state.portfolio().decision_journal[-1]["why"] and ns.UNSAVED["on"] is True and ns.UNSAVED["watch"]
        saves.clear()
        n = len(state.portfolio().decision_journal)
        _owner().post("/settings/reset", follow_redirects=False)
        assert len(state.portfolio().decision_journal) == n and not saves                       # nothing was in use: nothing to say
    finally:
        for k, v in keep.items():
            setattr(swing, k, v)


@pytest.mark.parametrize("odd", ["junk", {"a": 1}, 7, [None, 3, "x", {}, {"segment": SEG, "param": "score", "min": "abc"}, {**CLEAN, "id": "good"}]])
def test_a_damaged_list_stops_no_scan_page_or_undo(store, swing, odd):
    swing.entry_rules, n = odd, isinstance(odd, list)
    assert (er.refused_by(swing.entry_rules, SEG, {"part:quality": 10.0}) is not None) == n and er.floor_of(swing) == 60.0 and len(ns.in_use()) == n
    c = _owner()
    assert all(c.get(page).status_code == 200 for page in ("/trades", "/den", "/scan"))
    assert ns.undo("good")[0] == n and ns.use(ns.parse(FORM)[0]) == (True, "used") and len(ns.in_use()) == 1


@pytest.mark.parametrize("odd", [None, {SEG: None}, {SEG: {}}, {SEG: {"finds": None}}, {"gone": {"tried": 0, "older": {}, "newer": {}}}, {SEG: {"tried": 0, "older": {}, "newer": {}}}, {SEG: {"tried": 0, "older": None, "newer": None}}, [1], {SEG: "x"}, {SEG: 3},
                                 {SEG: {**HALVES, "finds": [None, {}, 7, {"state": "waiting"}, {"rule": CLEAN, "since": "2026-12-01", "state": "passed"}, {"rule": CLEAN, "since": 5, "state": "waiting"}, {"rule": {"segment": SEG}, "since": "2026-12-01", "state": "waiting"}]}}])
def test_a_damaged_evening_record_stops_no_page(store, book, odd):
    book.trades[:] = _many()
    store.settings[ns.DOC] = {"segments": odd}
    page = _owner().get("/trades", params=FORM | {"ns_run": "1"})
    assert page.status_code == 200 and "could not be worked out" not in page.text and 'data-ns-result="passed"' in page.text       # the Run beside it is answered
    ns.LAST.clear()
    ns.nightly()
    assert set(ns.LAST["segments"]) == set(er.SEGMENTS)


def test_a_settings_save_and_a_mode_switch_keep_the_limits(store, swing):
    kept = [{**CLEAN, "id": "good"}]
    swing.entry_rules, store.settings["default"] = list(kept), {"entry_rules": list(kept)}
    c = _owner()
    for path, form in (("/settings/mode", {"mode": "nifty200_momentum"}), ("/settings", {"score_decay_exit": "41"}), ("/settings/mode", {"mode": SEG})):
        assert c.post(path, data=form, follow_redirects=False).status_code == 303
        assert state.cfg().entry_rules == kept == store.settings["default"]["entry_rules"] and state.engine().cfg is state.cfg()


def test_what_does_not_pass_cannot_be_used(store, book):
    cfg = state.cfg()
    book.trades[:] = _many(edge=0)
    assert ns.use(ns.parse(FORM)[0]) == (False, "not_passed") and cfg.entry_rules == []
    book.trades[:] = _many()
    from trading.modes import MODE_LOCK
    import threading
    got = []
    MODE_LOCK.acquire()
    try:
        import web.new_strategy as mod
        import trading.modes as modes
        real = modes.holding_mode_lock
        modes.holding_mode_lock = lambda timeout=None: real(timeout=0.05)
        t = threading.Thread(target=lambda: got.append(mod.use(ns.parse(FORM)[0])))
        t.start(), t.join()
        modes.holding_mode_lock = real
    finally:
        MODE_LOCK.release()
    assert got == [(False, "busy")] and cfg.entry_rules == []


def test_an_undo_the_database_did_not_take_is_stored_when_it_answers_again(store, book, swing, monkeypatch):
    """Review, 24 Dec: it waited for 18:52 or a click, and any restart before brought the undone limit back."""
    from web import scheduler
    answering = {"on": True}
    monkeypatch.setattr("web.routes.settings_routes._settings_stored", lambda o: answering["on"] and bool(store.settings.update(default=dict(o)) or True))
    monkeypatch.setattr(db, "is_connected", lambda: answering["on"])
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": dict(store.settings.get(doc_id) or {}) if answering["on"] else 1 / 0)
    monkeypatch.setattr(state, "heal_after_reconnect", lambda: None)
    assert _use(**FORM) == (True, "used") and store.settings["default"]["entry_rules"]
    answering["on"] = False
    assert ns.undo(swing.entry_rules[0]["id"]) == (True, "undone_not_stored")
    scheduler._portfolio_save_retry()
    assert ns.UNSAVED["on"] and store.settings["default"]["entry_rules"]                        # still away
    monkeypatch.setattr(db, "is_connected", lambda: True)
    scheduler._portfolio_save_retry()                                                           # a link that does not hand anything over
    assert ns.UNSAVED["on"] and store.settings["default"]["entry_rules"]
    answering["on"] = True
    scheduler._portfolio_save_retry()
    assert not ns.UNSAVED["on"] and store.settings["default"]["entry_rules"] == []


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(t=1000.0)
    monkeypatch.setattr(ns, "time", SimpleNamespace(monotonic=lambda: now.t))
    return now


def test_a_save_given_up_on_that_lands_late_does_not_bring_back_what_was_undone(store, book, swing, clock, monkeypatch):
    """Review, 24 Dec: "Use" was given up after 20 seconds, Undo confirmed a second later, and then the first write
    landed: the undone limit was in the database again, and the next change or the evening put it back to use."""
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": dict(store.settings.get(doc_id) or {}))
    with monkeypatch.context() as m:
        m.setattr("web.routes.settings_routes._settings_stored", lambda o: False)
        assert _use(**FORM) == (True, "used_not_stored")
    late = list(swing.entry_rules)
    assert ns.undo(late[0]["id"]) == (True, "undone") and not ns.UNSAVED["on"]
    store.settings["default"]["entry_rules"] = late                                            # the first write arrives
    assert ns._stored_rules(swing) == []                                                       # a change made now starts from the list in use
    ns.restore()
    assert swing.entry_rules == []
    ns.retry()
    assert store.settings["default"]["entry_rules"] == []
    ns.retry()                                                                                 # as it should be, but it may still land
    assert ns.UNSAVED["watch"]
    store.settings["default"]["entry_rules"] = late
    clock.t += ns.LATE_S + 1
    ns.retry()                                                                                 # looked at once more after the last moment it can land
    assert store.settings["default"]["entry_rules"] == [] and ns.UNSAVED["watch"]
    ns.retry()
    assert not ns.UNSAVED["watch"]
    asked = []
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": asked.append(1) or {})
    ns.retry()
    assert not asked


def test_a_retry_reads_without_the_lock_and_writes_nothing_that_is_there(store, swing, monkeypatch):
    """Review, 24 Dec: with 11 seconds an answer it held the lock for 20 seconds of every minute, and never finished."""
    from trading.modes import MODE_LOCK
    held, wrote = [], []

    def read(doc_id="default"):
        import threading
        got = []
        t = threading.Thread(target=lambda: got.append(MODE_LOCK.acquire(blocking=False)) or got[0] and MODE_LOCK.release())
        t.start(), t.join()
        held.append(not got[0])
        return dict(store.settings.get(doc_id) or {})
    monkeypatch.setattr(db, "load_settings_strict", read)
    monkeypatch.setattr("web.routes.settings_routes._settings_stored", lambda o: wrote.append(o) or True)
    rule = {"segment": SEG, "param": "part:quality", "min": 50.0, "max": None, "id": "a"}
    swing.entry_rules, store.settings["default"] = [rule], {"entry_rules": [dict(rule)]}
    ns.UNSAVED["on"] = True
    ns.retry()
    assert held == [False] and not wrote and not ns.UNSAVED["on"]
    ns.UNSAVED["on"], store.settings["default"] = True, {}
    ns.retry()
    assert wrote == [{"entry_rules": [rule]}] and not ns.UNSAVED["on"]
    swing.entry_rules, ns.UNSAVED["on"] = [], True
    ns.retry()
    assert len(wrote) == 1 and not ns.UNSAVED["on"]                                            # none in use and none stored: the same


def test_a_retry_that_was_overtaken_by_a_click_says_nothing(store, swing, monkeypatch):
    """The stored list was read before the click: it must not call the click's own change stored, or write over it."""
    def read(doc_id="default"):
        ns.note_saved(False)                                                                   # a click that the database did not take, meanwhile
        return {"entry_rules": []}
    monkeypatch.setattr(db, "load_settings_strict", read)
    monkeypatch.setattr("web.routes.settings_routes._settings_stored", lambda o: 1 / 0)
    ns.UNSAVED["on"] = True
    ns.retry()
    assert ns.UNSAVED["on"]


def test_a_retry_gives_way_to_a_pass(store, swing, monkeypatch, caplog):
    import threading
    from trading.modes import MODE_LOCK
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": {})
    swing.entry_rules, ns.UNSAVED["on"] = [{"segment": SEG, "param": "part:quality", "min": 50.0, "max": None, "id": "a"}], True
    go, done = threading.Event(), threading.Event()
    t = threading.Thread(target=lambda: MODE_LOCK.acquire() and (go.set(), done.wait(20), MODE_LOCK.release()))
    t.start(), go.wait(20)
    try:
        began = time.monotonic()
        ns.retry()
        took = time.monotonic() - began
    finally:
        done.set(), t.join()
    assert took < 3 and ns.UNSAVED["on"] and "does not answer" not in caplog.text


@pytest.mark.parametrize("what, value", [("min_score_to_enter", 71.0), ("stop_loss_pct", -0.09)])
def test_a_change_of_your_settings_between_test_and_use_stops_the_use(store, book, swing, monkeypatch, what, value):
    """Review, 24 Dec: only the limits were compared, so a change tested on a floor of 60 could be used on one of 71."""
    real = ns.run

    def saved_meanwhile(spec):
        out = real(spec)
        swing.preset_overrides = {**swing.preset_overrides, SEG: {what: value}}
        return out
    monkeypatch.setattr(ns, "run", saved_meanwhile)
    assert _use(**FORM) == (False, "changed") and swing.entry_rules == []
    swing.preset_overrides = {k: v for k, v in swing.preset_overrides.items() if k != SEG}
    monkeypatch.setattr(ns, "run", lambda spec: (real(spec), setattr(swing, "cash_reserve_pct", swing.cash_reserve_pct + .1))[0])        # a scan ran meanwhile: no change
    assert _use(**FORM) == (True, "used")


def test_while_your_settings_are_unread_nothing_is_tested_stored_or_called_absent(store, book, swing, monkeypatch):
    monkeypatch.setitem(state.SETTINGS_READ, "ok", False)
    monkeypatch.setattr(state, "settings_ready", lambda: False)
    monkeypatch.setattr(ns, "run", lambda spec: 1 / 0)
    with pytest.raises(RuntimeError, match="not read yet"):
        ns.nightly(datetime(2026, 12, 23, 18, 52))
    assert ns.DOC not in store.settings and ns.store_again() == (False, "settings")
    c = _owner()
    page = c.get("/trades?ns_run=1&" + "&".join(f"{k}={v}" for k, v in {"ns_segment": SEG, **FORM}.items())).text
    assert "stored settings are not read yet, so this would be tested on the app" in page
    for where in ("/trades", "/den"):
        html = c.get(where).text
        assert "data-ns-unread" in html and "None in use: every segment buys by its own floor" not in html


def test_a_database_that_does_not_confirm_is_said_and_asked_again(store, book, swing, monkeypatch):
    """Review: 'Press again later' could not work: the limit was gone from the page, or
    was stored a second time."""
    answers = []
    monkeypatch.setattr("web.routes.settings_routes._settings_stored", lambda o: answers and answers.pop(0) and bool(store.settings.update(default=o) or True))
    assert _use(**FORM) == (True, "used_not_stored") and "did not confirm" in book.decision_journal[-1]["why"]
    c = _owner()
    page = c.get("/trades?ns_said=used_not_stored").text
    assert "data-ns-unsaved" in page and "Store again" in page and "Store again" in c.get("/den").text
    assert c.post("/trades/new-strategy/store", data={"back": "den"}, follow_redirects=False).headers["location"] == "/den?ns_said=not_stored#new-strategy" and ns.UNSAVED["on"]
    answers.append(True)
    assert c.post("/trades/new-strategy/store", follow_redirects=False).headers["location"] == "/trades?ns_said=stored#new-strategy"
    assert not ns.UNSAVED["on"] and store.settings["default"]["entry_rules"] == swing.entry_rules != [] and "data-ns-unsaved" not in c.get("/trades").text
    assert ns.store_again() == (True, "nothing_waits")                                          # nothing owed: nothing written, and not called stored
    page = c.get("/trades?ns_said=nothing_waits").text
    assert "Nothing is waiting any more" in page and "Stored." not in page
    assert ns.undo(swing.entry_rules[0]["id"]) == (True, "undone_not_stored") and ns.UNSAVED["on"]
    answers.append(True)
    ns.nightly(datetime(2026, 12, 23, 18, 52))                                                   # the evening run asks again too
    assert not ns.UNSAVED["on"] and store.settings["default"]["entry_rules"] == []


def test_a_start_up_without_settings_never_erases_the_stored_limits(store, book, swing, monkeypatch):
    kept = {"segment": "short", "param": "part:quality", "min": 40.0, "max": None, "id": "old"}
    store.settings["default"] = {"entry_rules": [kept]}
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": dict(store.settings["default"]))
    assert swing.entry_rules == [] and _use(**FORM) == (True, "used")
    assert [r["segment"] for r in swing.entry_rules] == ["short", SEG] and store.settings["default"]["entry_rules"] == swing.entry_rules
    ns.undo(swing.entry_rules[1]["id"])
    assert swing.entry_rules == [kept]
    swing.entry_rules = []
    ns.restore()                                                                                # the database is back
    assert swing.entry_rules == [kept]
    # a change the database did not confirm is ahead of it: the next one starts from ours
    newer = {**kept, "min": 45.0, "id": "newer"}
    swing.entry_rules, ns.UNSAVED["on"] = [newer], True
    assert _use(**FORM) == (True, "used") and swing.entry_rules[0] == newer and not ns.UNSAVED["on"]
    swing.entry_rules = [kept]
    # it does not answer: nothing new is used, an Undo still works for now
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": 1 / 0)
    ns.restore()
    assert _use(**FORM) == (False, "unread") and swing.entry_rules == [kept] and ns.undo("old")[0] and swing.entry_rules == []


# ------------------------------------------------------- twelfth review, 24 Dec --
def test_undo_works_beside_a_damaged_copy_of_the_same_limit(store, book, swing):
    good = {**CLEAN, "id": "a"}
    for rules in ([{"id": "a"}, dict(good)], [dict(good), {"id": "a"}], [{**good, "min": "50"}]):
        swing.entry_rules, n = rules, len(book.decision_journal)
        assert [r["id"] for r in ns.in_use()] == ["a"] and ns.undo("a") == (True, "undone") and ns.in_use() == []
        assert [e["action"] for e in book.decision_journal[n:]] == ["NEW_STRATEGY_UNDONE"] and "at least 50" in book.decision_journal[-1]["why"]


@pytest.fixture()
def live(store, monkeypatch):
    """A database that is expected, connected and answers `strict`."""
    store.strict = lambda doc_id="default": dict(store.settings.get(doc_id) or {})
    monkeypatch.setattr(db, "mongo_expected", lambda: True)
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": store.strict(doc_id))
    return store


def test_nothing_is_changed_while_the_stored_settings_are_not_read(live, book, swing, monkeypatch):
    """The test would run on the app's own floors. The general rule - nothing bought until
    the settings are in use, the limits among them - is state.settings_ready's."""
    monkeypatch.setitem(state.SETTINGS_READ, "ok", False)
    monkeypatch.setattr(state, "settings_ready", lambda: False)
    monkeypatch.setattr(ns, "run", lambda spec: pytest.fail("tested on the app's own floors"))
    live.settings["default"], swing.entry_rules = {"entry_rules": [{**CLEAN, "id": "a"}]}, []
    assert _use(**FORM) == (False, "settings") and ns.undo("a") == (False, "settings") and [r["id"] for r in live.settings["default"]["entry_rules"]] == ["a"]
    page = _owner().get("/trades?ns_said=settings").text
    assert "Your stored limits are not read yet" in page and "None in use" not in page and "your stored settings are not read yet" in page


def test_the_limits_come_back_with_the_settings(monkeypatch):
    """They are one of the stored settings: a late reading brings them like any other."""
    c = Config()
    state._use_settings(c, {"entry_rules": [{**CLEAN, "id": "a"}], "preset_overrides": {SEG: {"min_score_to_enter": 71.0}}})
    assert [r["id"] for r in c.entry_rules] == ["a"] and er.rules_of(c, SEG) and "entry_rules" in {f.name for f in fields(c)}


def test_store_again_beside_an_undo_does_not_bring_the_limit_back(live, book, swing, monkeypatch):
    import threading
    swing.entry_rules, clicks = [{**CLEAN, "id": "a"}], []
    monkeypatch.setitem(ns.UNSAVED, "on", True)
    write = db.save_settings

    def slow(o, doc_id="default"):
        if not clicks:
            clicks.append(threading.Thread(target=lambda: clicks.append(ns.undo("a"))))
            clicks[0].start()
            clicks[0].join(0.3)
        return write(o, doc_id=doc_id)
    monkeypatch.setattr(db, "save_settings", slow)
    assert ns.store_again() == (True, "stored")
    clicks[0].join(5)
    assert clicks[1] == (True, "undone") and swing.entry_rules == [] == live.settings["default"]["entry_rules"]


def test_store_again_answers_busy_while_a_pass_runs(monkeypatch):
    from contextlib import contextmanager
    from trading import modes

    @contextmanager
    def busy(timeout=None):
        raise modes.ModeBusy()
        yield
    monkeypatch.setattr(modes, "holding_mode_lock", busy)
    assert ns.store_again() == (False, "busy")


def test_a_damaged_find_is_read_in_its_clean_form():
    find = {"rule": {"segment": SEG, "param": "part:quality", "min": "50"}, "since": "2026-12-01", "state": "waiting"}
    got = ns._good({SEG: {"finds": [find, {**find, "rule": {"min": 1}}]}})[SEG]["finds"]
    assert len(got) == 1 and got[0]["rule"] == er.clean_rule(find["rule"]) and got[0]["rule"]["min"] == 50.0 and "max" in got[0]["rule"]


def test_an_undo_beside_the_evening_read_holds(live, book, swing):
    """The evening read the stored list, the click stored a new one, and the old list came
    back into the scan."""
    import threading
    swing.entry_rules = [{**CLEAN, "id": "a"}]
    live.settings["default"], clicks = {"entry_rules": [{**CLEAN, "id": "a"}]}, []

    def slow(doc_id="default"):
        stored = dict(live.settings.get(doc_id) or {})
        if doc_id == "default" and not clicks:
            clicks.append(threading.Thread(target=lambda: clicks.append(ns.undo("a"))))
            clicks[0].start()
            clicks[0].join(0.3)                                                                 # it waits: this read holds the lock
        return stored
    live.strict = slow
    ns.restore()
    clicks[0].join(5)
    assert clicks[1] == (True, "undone") and swing.entry_rules == [] == live.settings["default"]["entry_rules"] and ns.in_use() == []


def test_each_segment_gets_its_own_line_of_the_day(tmp_path):
    from trading.engine import TradingEngine
    from trading.paper import Portfolio
    cfg = Config(state_dir=str(tmp_path))
    e, now = TradingEngine(cfg, Portfolio.fresh(cfg)), datetime(2026, 12, 23, 4)
    for mode in ("intraday", SEG, SEG, "intraday"):
        e._journal_once_a_day("NEW_STRATEGY_BLOCKED", now, {"mode": mode}, each="mode")
        e._journal_once_a_day("ANY_OTHER", now, {"mode": mode})
    assert [(x["action"], x["mode"]) for x in e.portfolio.decision_journal if x["action"] in ("NEW_STRATEGY_BLOCKED", "ANY_OTHER")] == [("NEW_STRATEGY_BLOCKED", "intraday"), ("ANY_OTHER", "intraday"), ("NEW_STRATEGY_BLOCKED", SEG)]


@pytest.mark.parametrize("floor,shown", [(62.4, "62.4"), (57.5, "57.5"), (63.47, "63.47"), (62.0, "62")])
def test_a_floor_shows_its_decimals_on_every_screen(floor, shown):
    from web.templating import templates
    assert templates.env.filters["num"](floor) == shown
    import re
    from pathlib import Path
    pages = "".join((Path(state.__file__).parent / "templates" / f"{p}.html").read_text() for p in ("chart", "dashboard", "lens", "scan"))
    assert not re.search(r"(?:gates|breadth|summary|watch)\.(?:buy_)?floor \| round\(0\)|buy_mark \| round\(0\)", pages)


def test_the_answer_is_about_the_limits_in_force(store, book, swing, monkeypatch):
    """Second review: 'already in use' stood above 'None in use', and 'already undone'
    beside a limit that was still in force."""
    kept = {**ns.parse(FORM)[0]["rules"][0], "id": "old"}
    store.settings["default"] = {"entry_rules": [kept]}
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": dict(store.settings["default"]))
    assert _use(**FORM) == (True, "used") and swing.entry_rules == [kept] and _use(**FORM) == (False, "already")
    store.settings["default"] = {"entry_rules": []}                                             # undone by the copy of the app before a restart
    assert ns.undo("old") == (True, "undone") and swing.entry_rules == [] and ns.undo("old") == (False, "gone")
    store.settings["default"] = {"entry_rules": [kept]}
    ns.nightly(datetime(2026, 12, 23, 18, 52))
    assert swing.entry_rules == [kept]                                                          # a start-up read that failed is made good the same evening


# ------------------------------------------------------------------ the page --
def test_the_page_runs_a_change_and_offers_it_only_when_it_passes(store, book):
    book.trades[:] = _many()
    c = _owner()
    page = c.get("/trades").text
    assert 'id="new-strategy"' in page and page.index('id="segment-performance"') < page.index('id="new-strategy"') and "None in use" in page and "first search runs at 18:52" in page
    assert "data-ns-result" not in page and "Yes, use this" not in page and "(floor now 60)" in page
    page = c.get("/trades", params=FORM).text
    assert 'data-ns-result="passed"' in page and "Yes, use this" in page and "It passes in both halves" in page and "losers and" in page and "−₹" in page and "1 useless limit in 100" in page
    ns.nightly(datetime(2026, 12, 23, 18, 52))
    page = c.get("/trades").text
    assert "data-ns-evening" in page and "Quality (score part) at least" in page and "too few trades yet" in page
    book.trades[:] = book.trades[:60]
    store.settings.clear(), ns.LAST.clear()
    page = c.get("/trades", params=FORM).text
    assert 'data-ns-result="not-passed"' in page and "Yes, use this" not in page and "Too few trades to tell yet" in page
    page = c.get("/trades", params={**FORM, "ns_min1": "abc"}).text
    assert "a limit must be a number" in page and "data-ns-result" not in page


def test_the_buttons_and_mars_den(store, book):
    cfg = state.cfg()
    cfg.mode, cfg.entry_rules, cfg.preset_overrides = SEG, [], {}
    cfg.apply_mode_preset()
    book.trades[:] = _many()
    c = _owner()
    r = c.post("/trades/new-strategy/use", data=FORM, follow_redirects=False)
    assert r.headers["location"] == "/trades?ns_said=used#new-strategy" and len(cfg.entry_rules) == 1
    page, den = c.get("/trades?ns_said=used").text, c.get("/den").text
    for html in (page, den):
        assert "Quality (score part) at least 50" in html and "/trades/new-strategy/undo" in html and cfg.entry_rules[0]["id"] in html
    assert "In use from the next scan" in page and "Limits from New strategy" in den
    r = c.post("/trades/new-strategy/undo", data={"id": cfg.entry_rules[0]["id"], "back": "den"}, follow_redirects=False)
    assert r.headers["location"] == "/den?ns_said=undone#new-strategy" and cfg.entry_rules == [] and "The next scan buys as before" in c.get("/den?ns_said=undone").text
    assert c.post("/trades/new-strategy/use", data={"ns_segment": "x"}, follow_redirects=False).headers["location"] == "/trades?ns_said=bad#new-strategy"
    assert c.post("/trades/new-strategy/other", data={}, follow_redirects=False).headers["location"].startswith("/trades?ns_said=bad")


def test_nobody_else_can_change_it(store, book):
    from fastapi.testclient import TestClient

    from web.main import app
    book.trades[:] = _many()
    r = TestClient(app).post("/trades/new-strategy/use", data=FORM, follow_redirects=False)
    assert r.status_code == 303 and "/login" in r.headers["location"] and state.cfg().entry_rules == []


def test_a_shared_login_sees_none_of_it(store, book, monkeypatch):
    """Second review: the section was shown to the viewer, limits and finds included."""
    from web import auth
    book.trades[:] = _many()
    state.cfg().entry_rules = [{"segment": SEG, "param": "part:quality", "min": 50.0, "max": None}]
    c = _owner()
    assert "data-new-strategy" in c.get("/trades").text
    who = auth.current_user
    monkeypatch.setattr(auth, "current_user", lambda r: {**who(r), "role": "viewer"})
    page = c.get("/trades", params=FORM)
    assert page.status_code == 200 and "data-new-strategy" not in page.text and "Quality (score part)" not in page.text


def test_a_price_store_that_does_not_answer_is_no_verdict(store, book, monkeypatch):
    book.trades[:] = _many()
    _keep({"IN.NS": _row(score=57.0)}, at="2026-12-01T03:50:00")
    monkeypatch.setattr(db, "history_docs", lambda names, rows=0, strict=False: 1 / 0 if strict else {})
    q = {"ns_run": "1", "ns_segment": SEG, "ns_min0": "55"}
    assert "could not be worked out just now" in _owner().get("/trades", params=q).text and ns.use(ns.parse(q)[0]) == (False, "unread")


def test_a_fault_shows_as_a_message(store, book, monkeypatch):
    book.trades[:] = _many()
    monkeypatch.setattr(ns, "closed_trades", lambda p: 1 / 0)
    page = _owner().get("/trades", params=FORM)
    assert page.status_code == 200 and "could not be worked out just now (ZeroDivisionError)" in page.text


# --------------------------------------------- records the book has moved out --
def _bought_and_sold(tmp_path, monkeypatch):
    """A buy of the real scan and its real sale."""
    from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine
    e = _scan_engine(tmp_path, monkeypatch)
    e.portfolio.positions, e.portfolio.cash = {}, 5e7
    e.scan()
    pos = e.portfolio.positions["UPP.NS"]
    e._close("UPP.NS", pos.entry_price * 1.05, "TAKE_PROFIT", datetime.utcnow())
    return e.portfolio.trades[-1]


def test_a_real_buy_carries_the_readings_and_the_scan_row_the_rest(tmp_path, monkeypatch, store, book):
    book.trades[:] = [_bought_and_sold(tmp_path, monkeypatch)]
    one, = ns.closed_trades(book)[0]["nifty200_momentum"]
    assert {"score", "volume_trend", "part:momentum", "part:quality"} <= set(one["read"]) and one["read"]["score"] >= 62


def test_a_record_moved_to_the_database_is_read_from_there_once(tmp_path, monkeypatch, store, book):
    """The book keeps 3 MB of records; an older trade has only a pointer."""
    t = _bought_and_sold(tmp_path, monkeypatch)
    whole, asked = t.trade_evidence, []
    book.trades[:] = [t]
    want = ns.closed_trades(book)[0]["nifty200_momentum"]
    t.trade_evidence = {"schema": 1, "trade_id": whole["trade_id"], "archived": True}
    monkeypatch.setattr(db, "buy_records", lambda ids: asked.append(list(ids)) or ({whole["trade_id"]: whole["entry"]} if ids else {}))
    ns._BUYS.clear()
    for _ in range(2):
        got, why = ns.closed_trades(book)
        assert got["nifty200_momentum"] == want and not why["with no buy record"]
    assert asked == [[whole["trade_id"]], []]
    ns._BUYS.clear()


def test_a_database_that_does_not_answer_stops_the_run_and_the_click(tmp_path, monkeypatch, store, book):
    t = _bought_and_sold(tmp_path, monkeypatch)
    t.trade_evidence = {"schema": 1, "trade_id": t.trade_evidence["trade_id"], "archived": True}
    book.trades[:] = [t]
    ns._BUYS.clear()
    monkeypatch.setattr(db, "_CONNECTED", False)
    q = {"ns_run": "1", "ns_segment": "nifty200_momentum", "ns_min0": "70"}
    said = ns.page(q)
    assert said["result"] is None and "could not be worked out" in said["error"]
    before = list(state.cfg().entry_rules)
    assert ns.use(ns.parse(q)[0]) == (False, "unread") and state.cfg().entry_rules == before
    with pytest.raises(RuntimeError):
        ns.nightly()
    assert ns.DOC not in store.settings                                # yesterday's search stays


def test_half_an_answer_about_the_scans_is_no_answer(monkeypatch):
    monkeypatch.setattr(db, "_CONNECTED", False)
    monkeypatch.delenv("MONGO_URL", raising=False)
    assert list(db.load_scan_readings(SEG, "2026-01-01")) == []         # no database configured
    monkeypatch.setenv("MONGO_URL", "mongodb://x")
    with pytest.raises(RuntimeError):
        list(db.load_scan_readings(SEG, "2026-01-01"))


def test_only_the_wanted_fields_are_asked_from_the_archive(monkeypatch):
    class Coll:
        def create_index(self, key):
            self.index = key

        def find(self, q, fields):
            self.q, self.fields = q, fields
            return [{"trade_id": "a", "entry": {"components": {"quality": 5.0}, "gates": {"score": {"value": 70.0}}}}, {"trade_id": "b"}]

    c = Coll()
    monkeypatch.setattr(db, "_CONNECTED", True)
    monkeypatch.setattr(db, "_DB", type("D", (), {"trade_evidence": c})())
    assert db.buy_records([]) == {} and er.readings_of_buy(db.buy_records(["a", "b"])["a"]) == {"score": 70.0, "part:quality": 5.0}
    assert c.q == {"trade_id": {"$in": ["a", "b"]}} and c.index == "trade_id" and set(c.fields) == {
        "_id", "trade_id", "entry.components", "entry.gates.score.value", "entry.gates.volume.value", "entry.gates.volume_spike.value",
        "entry.fill.price", "entry.fill.stop", "entry.fill.target", "entry.bar.interval", "entry.bar.last_bar"}        # these five: the report card


# ------------------------------------------------------------ the rule, at random --
@pytest.mark.parametrize("seed", range(2))
def test_no_limit_gets_past_the_evening_search_unproved(store, book, monkeypatch, seed):
    """Random evenings, Runs, uses, undos and restarts over a growing book. Whatever is put
    to use: every end of it that was not in force has passed on the trades bought since
    every suggestion on that end, or is the very limit of one that did. And no suggestion
    is ever forgotten, or judged twice."""
    monkeypatch.setattr(ns, "added", lambda *a: {"rows": [], "still_open": 0, "no_bars": 0, "thin": 0, "instead": 0, "passes": 0, "cut": 0})
    rnd, cfg, every, seen, used, n = random.Random(seed), state.cfg(), [], {}, 0, len(book.decision_journal)
    keep = cfg.min_score_to_enter
    for i in range(1500):
        q, m = rnd.random() * 100, rnd.random() * 100
        good = (q >= 45) + (m <= 70 if i < 700 else m > 70) - 1                                   # one reading holds good, the other turns round
        day = (date(2026, 1, 1) + timedelta(days=i // 5)).isoformat()
        every.append(_trade(f"S{i}.NS", net=rnd.gauss(0, 5000) + 4000 * good, day=day, key=str(i), parts={"quality": q, "momentum": m}, score=60 + rnd.random() * 30))
    for step in range(60):
        day = date(2026, 1, 1) + timedelta(days=100 + 3 * step)
        floor, limits = er.floor_of(ns.segment_cfg(SEG)), er.rules_of(cfg, SEG)
        # what the limits in use refuse is not bought from then on
        book.trades[:] = [t for t in every if t.entry_date.date() <= day and not (getattr(t, "gone", False))]
        for t in every:
            if day < t.entry_date.date() <= day + timedelta(days=3):
                r = {f"part:{k}": v for k, v in t.trade_evidence["entry"]["components"].items()}
                t.gone = t.entry_score < floor or bool(er.refused_by(limits, SEG, r))
        ns.nightly(datetime(day.year, day.month, day.day, 18, 52))
        finds = ns.latest()["segments"][SEG]["finds"]
        for f in finds:
            seen.setdefault((f["since"], f["words"]), f["rule"])
        assert {(f["since"], f["words"]) for f in finds} == set(seen)
        if rnd.random() < 0.1:
            ns.LAST.clear()                                                                      # a restart
        for _ in range(4):
            name = rnd.choice(("part:quality", "part:momentum"))
            near = [f["rule"] for f in finds if f["rule"]["param"] == name] or [{"min": 50.0, "max": None}]
            base = rnd.choice(near)
            lo, hi = ((x if x is None else round(x + rnd.choice((0, 0, -5, 3, 8)), 2)) for x in (base["min"], base["max"]))
            lo, hi = (lo if lo is not None or rnd.random() < 0.7 else 20.0), (hi if hi is not None or rnd.random() < 0.7 else 85.0)
            more = rnd.choice(({}, {}, {"ns_param2": "part:momentum" if name == "part:quality" else "part:quality", rnd.choice(("ns_min2", "ns_max2")): str(rnd.randrange(0, 101, 10))}))
            q = {**more, "ns_segment": SEG, "ns_param1": name, "ns_min1": "" if lo is None else str(lo), "ns_max1": "" if hi is None else str(hi), "ns_min0": rnd.choice(("", "", "60", "63"))}
            spec, error = ns.parse(q)
            if error:
                continue
            ends = er.new_ends(spec["rules"], ns.segment_cfg(SEG))
            rows = ns.closed_trades(book)[0][SEG]
            ns.add_readings(rows, SEG)
            rows = ns.let_in_today(rows, ns.segment_cfg(SEG))
            had = {r.get("id") for r in cfg.entry_rules}
            ok, _why = ns.use(spec)
            if ok:
                used += 1
                new = [r for r in cfg.entry_rules if r["id"] not in had]
                assert new and sorted((r["param"], k, r[k]) for r in new for k in ("min", "max") if r[k] is not None) == sorted((e["param"], k, e[k]) for e in ends for k in ("min", "max") if e[k] is not None)
                for e in ends:
                    for f in ns.latest()["segments"][SEG]["finds"]:
                        if er.same_side(f["rule"], e) and not any(g["state"] == "passed" and er.same(g["rule"], e) for g in finds):
                            assert er.judge_since(rows, e, f["since"])["state"] == "passed", (e, f)
        if cfg.entry_rules and rnd.random() < 0.25:
            assert ns.undo(rnd.choice(cfg.entry_rules)["id"])[0]
    said = [(e["action"], e["find"]["since"], e["find"]["words"]) for e in book.decision_journal[n:] if e["action"].startswith("NEW_STRATEGY_") and "find" in e]
    assert len(said) == len(set(said)) and {(a, b) for x, a, b in said if x == "NEW_STRATEGY_SUGGESTED"} == set(seen)
    assert _owner().get("/trades").status_code == 200 and cfg.min_score_to_enter == keep
    print("seed", seed, "suggested", len(seen), "put to use", used, "journal", len(said))
