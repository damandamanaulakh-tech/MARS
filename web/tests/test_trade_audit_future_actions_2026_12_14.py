"""Row S36 (R10; owner "OK", and the S7 answer: "only the company's announced
action, effective on or before the audit day").

The owner's trade audit (/trades?audit=1 and its Correct buttons) took every
split/bonus with an ex-date after the buy, with no upper date. An action NSE
has announced for a later day therefore:
  * restated an open holding (qty x ratio, entry / ratio) before the market
    had - the entry halved while the price was still pre-split; and
  * scaled the day's candles by its ratio for every fill before it, open and
    closed, so a right fill read as wrong and a "correction" moved cash.

Now only actions effective by the audit day count; on the ex-date itself an
action counts from 09:15 IST (the 09:20 ex-date adjuster's own rule). A later
one is listed as announced and left to the adjuster on its ex-date.

BLSE split 10 -> 5 (factor 2), ex 6 Oct 2026; bought 1 Oct at 320.16.
"""
from __future__ import annotations

from datetime import datetime

import pytest

from trading.config import Config
from trading.paper import PaperPosition
from web import db, state, trade_audit as ta
from web.tests.test_trade_audit_2026_10_21 import (BLSE_CA, _daily, _owner, _trade)

BONUS = "Bonus 1:1"
LATER_BONUS = [{"symbol": "BLSE", "exDate": "20-Dec-2026", "isin": "INE0NLT01010", "subject": BONUS}]


def _raw_daily():
    """The candles as served BEFORE the split: no back-adjustment yet (2x)."""
    return [{**c, "open": c["open"] * 2, "high": c["high"] * 2, "low": c["low"] * 2,
             "close": c["close"] * 2} for c in _daily()]


def _utc(day, h, m):
    """IST wall time on an October / December 2026 day -> naive UTC."""
    from zoneinfo import ZoneInfo
    from datetime import timezone
    y, mo, d = (int(x) for x in day.split("-"))
    return datetime(y, mo, d, h, m, tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(timezone.utc).replace(tzinfo=None)


def _pos():
    return PaperPosition(ticker="BLSE.NS", qty=100, entry_price=320.16,
                         entry_date=datetime(2026, 10, 1, 4, 0), sector="IT", peak_price=330.0,
                         entry_score=70.0, reasoning="f", stop_price=304.15, target_price=384.19)


@pytest.fixture(autouse=True)
def _clean():
    ta.clear_caches()
    yield
    ta.clear_caches()


# ------------------------------------------------------------------ the rule

@pytest.mark.parametrize("now,expected", [
    (("2026-10-05", 20, 0), ("2026-10-05", None)),
    (("2026-10-06", 9, 14), ("2026-10-06", "2026-10-06")),     # before the open
    (("2026-10-06", 9, 15), ("2026-10-06", None)),
    (("2026-10-07", 0, 30), ("2026-10-07", "2026-10-07")),     # IST day, not the UTC one
])
def test_the_audit_day_is_the_ist_day_and_holds_the_ex_date_until_the_open(now, expected):
    assert ta.audit_day(_utc(*now)) == expected


def test_effective_and_announced_split_on_the_audit_day():
    ca = ta.parse_ca_rows(BLSE_CA + LATER_BONUS)
    eff, later = ta.effective_actions(ca, ("2026-12-14", None))
    assert [c["ex_date"] for c in eff] == ["2026-10-06"]
    assert [c["ex_date"] for c in later] == ["2026-12-20"]
    eff, later = ta.effective_actions(ca, ("2026-10-06", "2026-10-06"))   # ex-date, pre-open
    assert eff == [] and len(later) == 2
    assert ta.not_yet_effective(["BLSE|2026-10-06", "BLSE|2026-10-05"], ("2026-10-06", "2026-10-06")) \
        == ["BLSE|2026-10-06"]


# ---------------------------------------------------------- open positions

@pytest.mark.parametrize("now", [("2026-10-05", 20, 0), ("2026-10-06", 9, 0)])
def test_an_open_holding_is_not_restated_for_a_split_that_has_not_happened(tmp_path, now):
    """The day before the ex-date, and the ex-date before 09:15: the candles
    are still unadjusted, the fill is right on its day, nothing is restated
    and no cash moves. The split is listed as announced. (Before the fix the
    candles were scaled x2 and the holding restated to 200 at 160.08.)"""
    cfg = Config(state_dir=str(tmp_path))
    r = ta.audit_position(_pos(), lambda *a: _raw_daily(), lambda *a: None, BLSE_CA,
                          cfg=cfg, now=_utc(*now))
    assert r["restate"] is None and r["ca_between"] == []
    assert r["buy"]["factor"] == 1.0 and r["buy"]["flag"] == ta.OK
    assert not r["flagged"] and r["delta_cash"] == 0.0
    assert r["ca_announced"] and "ex 2026-10-06" in r["ca_announced"][0]


@pytest.mark.parametrize("now", [("2026-10-06", 9, 15), ("2026-10-07", 11, 0)])
def test_from_the_open_on_the_ex_date_the_holding_is_restated_once(tmp_path, now):
    cfg = Config(state_dir=str(tmp_path))
    r = ta.audit_position(_pos(), lambda *a: _daily(), lambda *a: None, BLSE_CA,
                          cfg=cfg, now=_utc(*now))
    assert r["restate"]["qty"] == 200 and abs(r["restate"]["entry"] - 160.08) < 1e-6
    assert r["buy"]["factor"] == 2.0 and r["ca_announced"] == []


def test_a_later_announced_action_is_listed_and_only_the_effective_one_restates(tmp_path):
    cfg = Config(state_dir=str(tmp_path))
    r = ta.audit_position(_pos(), lambda *a: _daily(), lambda *a: None, BLSE_CA + LATER_BONUS,
                          cfg=cfg, now=_utc("2026-12-14", 11, 0))
    assert r["restate"]["ratio"] == 2.0 and r["restate"]["qty"] == 200    # not 4 / 400
    assert r["buy"]["factor"] == 2.0
    assert len(r["ca_announced"]) == 1 and "ex 2026-12-20" in r["ca_announced"][0]


# ---------------------------------------------------------- closed trades

def test_a_closed_trades_fills_are_not_scaled_by_a_split_still_to_come(tmp_path):
    """Bought 1 Oct, sold 5 Oct, audited 5 Oct evening: both fills sit in
    their (unadjusted) day ranges. Before the fix both legs were read against
    candles x2, flagged, and a correction rewrote them at double the price."""
    cfg = Config(state_dir=str(tmp_path))
    t = _trade(ticker="BLSE.NS", entry=320.16, exit_=318.0,
               entry_dt=datetime(2026, 10, 1, 4, 0), exit_dt=datetime(2026, 10, 5, 5, 0))
    r = ta.audit_trade(t, lambda *a: _raw_daily(), lambda *a: None, BLSE_CA, cfg=cfg,
                       now=_utc("2026-10-05", 20, 0))
    assert r["buy"]["factor"] == 1.0 and r["sell"]["factor"] == 1.0
    assert r["buy"]["flag"] == ta.OK and r["sell"]["flag"] == ta.OK
    assert not r["flagged"] and r["delta_cash"] == 0.0 and r["restate"] is None


# ------------------------------------------------------------- the button

def _book(p):
    pos = _pos()
    p.positions = {pos.ticker: pos}
    p.trades = []
    return pos


@pytest.fixture()
def book():
    p = state.portfolio()
    saved = (list(p.trades), dict(p.positions), p.cash, list(p.decision_journal))
    p.cash = 1_000_000.0
    try:
        yield p
    finally:
        p.trades, p.positions, p.cash, p.decision_journal = saved
        ta.clear_caches()


def test_a_restatement_is_never_applied_before_its_ex_date(book, tmp_path):
    """A result that carries a restatement (computed from the open on the
    ex-date) is refused when applied at a moment the action is not yet
    effective; applied after it, it restates once; again, it is refused."""
    cfg = Config(state_dir=str(tmp_path))
    pos = _book(book)
    res = ta.audit_all(book, [], lambda *a: _daily(), lambda *a: None, lambda s: BLSE_CA,
                       cfg=cfg, budget=0, now=_utc("2026-10-06", 10, 0))
    assert res["ca_asof"] == {"day": "2026-10-06", "preopen": None}
    row = next(r for r in res["rows"] if r["kind"] == "open")
    assert row["restate"]["qty"] == 200
    cash0 = book.cash
    out = ta.apply_corrections(book, res, [row["id"]], cfg=cfg, now=_utc("2026-10-06", 9, 0))
    assert not out["done"] and "not effective yet" in out["refused"][0]["why"]
    assert pos.qty == 100 and pos.entry_price == 320.16 and book.cash == cash0
    out = ta.apply_corrections(book, res, [row["id"]], cfg=cfg, now=_utc("2026-10-06", 10, 1))
    assert out["done"] and pos.qty == 200 and abs(pos.entry_price - 160.08) < 1e-6
    assert pos.ca_applied == ["BLSE|2026-10-06"]
    again = ta.apply_corrections(book, res, [row["id"]], cfg=cfg, now=_utc("2026-10-06", 10, 2))
    assert not again["done"]


def test_one_audit_day_for_every_row_and_a_cached_result_is_for_that_day_only(book, tmp_path, monkeypatch):
    cfg = Config(state_dir=str(tmp_path))
    _book(book)
    calls = []

    def fd(*a):
        calls.append(1)
        return _raw_daily() if day[0] == "2026-10-05" else _daily()
    fetchers = (fd, lambda *a: None, lambda s: BLSE_CA, lambda t: "")
    day = ["2026-10-05"]
    monkeypatch.setattr(ta, "audit_day", lambda now=None: (day[0], None))
    first = ta.run_audit(book, [], cfg=cfg, fetchers=fetchers, budget=0)
    row = next(r for r in first["rows"] if r["kind"] == "open")
    assert row["restate"] is None and row["ca_announced"]
    assert ta.run_audit(book, [], cfg=cfg, fetchers=fetchers, budget=0) is first    # same day: cached
    day[0] = "2026-10-07"
    ta._CANDLES.clear()                                  # the next day's candles are adjusted
    second = ta.run_audit(book, [], cfg=cfg, fetchers=fetchers, budget=0)
    assert second is not first
    assert next(r for r in second["rows"] if r["kind"] == "open")["restate"]["qty"] == 200


def test_the_audit_page_lists_an_announced_action(book, monkeypatch):
    _book(book)
    monkeypatch.setattr(ta, "upstox_fetchers",
                        lambda: (lambda *a: _raw_daily(), lambda *a: None, lambda s: BLSE_CA, lambda t: ""))
    monkeypatch.setattr(ta, "audit_day", lambda now=None: ("2026-10-05", None))
    monkeypatch.setattr(db, "count_pre_mars", lambda coll: 0)
    monkeypatch.setattr(db, "list_trades", lambda limit=0, include_pre_mars=False, with_ids=False: [])
    body = _owner().get("/trades?audit=1").text
    assert 'data-audit-announced="BLSE.NS"' in body and "announced, not effective yet" in body
    assert 'data-audit-restate="BLSE.NS"' not in body
