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
SPLIT_LABEL = "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 5/- Per Share ex 2026-10-06"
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
    # a correction line for these holdings left by another run (the shared
    # state folder) would read as "already corrected"
    p.decision_journal[:] = [e for e in p.decision_journal
                             if not (e.get("action") == "TRADE_PRICE_CORRECTED"
                                     and str(e.get("ticker", "")).startswith("BLSE"))]
    try:
        yield p
    finally:
        p.trades, p.positions, p.cash, p.decision_journal = saved
        ta.clear_caches()


def test_a_restatement_is_never_applied_before_its_ex_date(book, tmp_path):
    """A result that carries a restatement (read two sessions after the
    ex-date) is refused at a tap before the ex-date ("not effective yet") or
    near it (the edge of today); at a later tap it restates once, queues the
    stock's history re-fetch, and a repeat is refused."""
    from trading.engine import CA_REFETCH_DUE
    cfg = Config(state_dir=str(tmp_path))
    pos = _book(book)
    res = ta.audit_all(book, [], lambda *a: _daily(), lambda *a: None, lambda s: BLSE_CA,
                       cfg=cfg, budget=0, now=_utc("2026-10-08", 10, 0))
    assert res["ca_asof"] == {"day": "2026-10-08", "preopen": None}
    row = next(r for r in res["rows"] if r["kind"] == "open")
    assert row["restate"]["qty"] == 200 and row["corrected"] is not None
    cash0 = book.cash
    out = ta.apply_corrections(book, res, [row["id"]], cfg=cfg, now=_utc("2026-09-01", 10, 0))
    assert not out["done"] and "not effective yet" in out["refused"][0]["why"]
    out = ta.apply_corrections(book, res, [row["id"]], cfg=cfg, now=_utc("2026-10-06", 10, 0))
    assert not out["done"] and "edge of today" in out["refused"][0]["why"]
    assert pos.qty == 100 and pos.entry_price == 320.16 and book.cash == cash0
    CA_REFETCH_DUE.discard("BLSE.NS")
    out = ta.apply_corrections(book, res, [row["id"]], cfg=cfg, now=datetime.utcnow())  # a tap today
    assert out["done"] and pos.qty == 200 and abs(pos.entry_price - 160.08) < 1e-6
    assert pos.ca_applied == ["BLSE|2026-10-06"]
    assert "BLSE.NS" in CA_REFETCH_DUE                     # the stored series is re-fetched
    CA_REFETCH_DUE.discard("BLSE.NS")
    from web import scheduler
    assert "BLSE.NS" in scheduler._refetch_owed_from_journal(book)   # survives a restart too
    again = ta.apply_corrections(book, res, [row["id"]], cfg=cfg, now=datetime.utcnow())
    assert not again["done"]


@pytest.mark.parametrize("now,held", [
    (("2026-10-01", 20, 0), False),    # two sessions before (2-4 Oct closed): not yet the edge
    (("2026-10-05", 20, 0), True),     # the session before the ex-date
    (("2026-10-06", 9, 0), True),      # the ex-date, before and after the open
    (("2026-10-06", 11, 0), True),
    (("2026-10-07", 11, 0), True),     # the session after
    (("2026-10-08", 11, 0), False),    # two sessions after: settled
])
def test_no_correction_is_offered_at_the_edge_of_an_ex_date(tmp_path, now, held):
    """When Upstox adjusts its candles around an ex-date is not measured, so
    from the session before the ex-date to the session after, no fill of that
    name is corrected - open or closed - whichever basis the candles are on.
    (Without this, a candle series read at 09:10 and reused at 09:16 was
    scaled x2 and a right fill was rewritten at double the price.)"""
    cfg = Config(state_dir=str(tmp_path))
    for daily in (_raw_daily, _daily):                 # either basis: nothing moves near the edge
        r = ta.audit_position(_pos(), lambda *a: daily(), lambda *a: None, BLSE_CA,
                              cfg=cfg, now=_utc(*now))
        t = _trade(ticker="BLSE.NS", entry=320.16, exit_=318.0,
                   entry_dt=datetime(2026, 10, 1, 4, 0), exit_dt=datetime(2026, 10, 5, 5, 0))
        c = ta.audit_trade(t, lambda *a: daily(), lambda *a: None, BLSE_CA, cfg=cfg, now=_utc(*now))
        for row in (r, c):
            if held:
                assert row["corrected"] is None and row["delta_cash"] == 0.0
                assert "edge of today" in row["correction_held"] and row["ca_unsettled"] == ["2026-10-06"]
            else:
                assert not row.get("correction_held")


def test_a_holding_restated_before_its_ex_date_by_an_earlier_tap_is_flagged_not_corrected(tmp_path):
    """The fault this row fixes may already have restated a holding: qty 200 at
    160.08 with BLSE|2026-10-06 recorded, read on 5 Oct. It is shown with the
    reason and never corrected by the audit (a "correction" to the unadjusted
    candle would move cash for good)."""
    cfg = Config(state_dir=str(tmp_path))
    pos = _pos()
    pos.qty, pos.entry_price, pos.ca_applied = 200, 160.08, ["BLSE|2026-10-06"]
    r = ta.audit_position(pos, lambda *a: _raw_daily(), lambda *a: None, BLSE_CA,
                          cfg=cfg, now=_utc("2026-09-01", 11, 0))
    assert r["ca_restated_early"] == ["BLSE|2026-10-06"]
    assert "restated before its ex-date" in r["correction_held"] and r["corrected"] is None


def test_a_restatement_below_one_share_is_shown_never_applied(book, tmp_path):
    cfg = Config(state_dir=str(tmp_path))
    pos = _book(book)
    pos.qty = 5
    cons = [{"symbol": "BLSE", "exDate": "06-Oct-2026", "isin": "INE0NLT01010",
             "subject": "Consolidation Of Shares From Rs 1/- Per Share To Rs 10/- Per Share"}]
    daily = [{**c, "open": c["open"] * 20, "high": c["high"] * 20, "low": c["low"] * 20,
              "close": c["close"] * 20} for c in _daily()]   # 10x the unadjusted level
    res = ta.audit_all(book, [], lambda *a: daily, lambda *a: None, lambda s: cons,
                       cfg=cfg, budget=0, now=_utc("2026-10-08", 10, 0))
    row = next(r for r in res["rows"] if r["kind"] == "open")
    assert row["restate"]["qty"] == 0 and "less than one share" in row["correction_held"]
    out = ta.apply_corrections(book, res, [row["id"]], cfg=cfg, now=_utc("2026-10-08", 10, 1))
    assert not out["done"] and "less than one share" in out["refused"][0]["why"]
    assert pos.qty == 5


def test_announced_rights_and_sub_share_actions_are_described_truthfully(tmp_path):
    cfg = Config(state_dir=str(tmp_path))
    pos = _pos()
    pos.qty = 5
    later = [{"symbol": "BLSE", "exDate": "20-Dec-2026", "isin": "INE0NLT01010",
              "subject": "Consolidation Of Shares From Rs 1/- Per Share To Rs 10/- Per Share"},
             {"symbol": "BLSE", "exDate": "21-Dec-2026", "isin": "INE0NLT01010",
              "subject": "Rights 1:5 @ Premium Rs 100/-"}]
    r = ta.audit_position(pos, lambda *a: _daily(), lambda *a: None, BLSE_CA + later,
                          cfg=cfg, now=_utc("2026-12-14", 11, 0))
    assert len(r["ca_announced"]) == 1 and "less than one share" in r["ca_announced"][0]
    assert len(r["rights_announced"]) == 1 and "ex 2026-12-21" in r["rights_announced"][0]


def test_one_audit_day_for_every_row_and_a_cached_result_is_for_that_day_only(book, tmp_path, monkeypatch):
    cfg = Config(state_dir=str(tmp_path))
    _book(book)
    calls = []

    def fd(*a):
        calls.append(1)
        return _raw_daily() if day[0] == "2026-09-01" else _daily()
    fetchers = (fd, lambda *a: None, lambda s: BLSE_CA, lambda t: "")
    day = ["2026-09-01"]
    monkeypatch.setattr(ta, "audit_day", lambda now=None: (day[0], None))
    first = ta.run_audit(book, [], cfg=cfg, fetchers=fetchers, budget=0)
    row = next(r for r in first["rows"] if r["kind"] == "open")
    assert row["restate"] is None and row["ca_announced"]
    assert ta.run_audit(book, [], cfg=cfg, fetchers=fetchers, budget=0) is first    # same day: cached
    day[0] = "2026-10-08"
    ta._CANDLES.clear()                                  # by then the candles are adjusted
    second = ta.run_audit(book, [], cfg=cfg, fetchers=fetchers, budget=0)
    assert second is not first
    assert next(r for r in second["rows"] if r["kind"] == "open")["restate"]["qty"] == 200


def test_every_row_of_one_audit_reads_the_same_audit_day(book, tmp_path, monkeypatch):
    """audit_all asks the clock once: two holdings of one name are judged on
    one day even if the clock crosses 09:15 between them."""
    cfg = Config(state_dir=str(tmp_path))
    a, b = _pos(), _pos()
    b.entry_date = datetime(2026, 10, 1, 5, 0)
    book.positions = {"BLSE.NS": a, "BLSE2.NS": b}
    b.ticker = "BLSE2.NS"
    answers = iter([("2026-10-06", "2026-10-06"), ("2026-10-06", None), ("2026-10-06", None)])
    monkeypatch.setattr(ta, "audit_day", lambda now=None: next(answers))
    res = ta.audit_all(book, [], lambda *a: _raw_daily(), lambda *a: None,
                       lambda s: BLSE_CA if s.startswith("BLSE") else [], cfg=cfg, budget=0)
    assert res["ca_asof"] == {"day": "2026-10-06", "preopen": "2026-10-06"}
    rows = [r for r in res["rows"] if r["kind"] == "open"]
    assert len(rows) == 2 and all(r["restate"] is None and r["ca_announced"] for r in rows)


def test_the_audit_page_lists_an_announced_action(book, monkeypatch):
    _book(book)
    monkeypatch.setattr(ta, "upstox_fetchers",
                        lambda: (lambda *a: _raw_daily(), lambda *a: None, lambda s: BLSE_CA, lambda t: ""))
    monkeypatch.setattr(ta, "audit_day", lambda now=None: ("2026-10-05", None))
    monkeypatch.setattr(db, "count_pre_mars", lambda coll: 0)
    monkeypatch.setattr(db, "list_trades", lambda limit=0, include_pre_mars=False, with_ids=False: [])
    body = _owner().get("/trades?audit=1").text
    assert 'data-audit-announced="BLSE.NS"' in body and "announced, not effective yet" in body
    assert "if the app runs within 5 sessions of it" in body
    assert 'data-audit-held="BLSE.NS"' in body and "edge of today" in body     # ex-date tomorrow
    assert 'data-audit-restate="BLSE.NS"' not in body


def test_a_tap_from_a_page_read_on_another_audit_day_changes_nothing(book, monkeypatch):
    """The page carries the audit day it showed; a tap after the day (or 09:15)
    changed is refused instead of applying rows the owner never saw."""
    from web.routes import positions as positions_routes
    pos = _book(book)
    monkeypatch.setattr(ta, "upstox_fetchers",
                        lambda: (lambda *a: _daily(), lambda *a: None, lambda s: BLSE_CA, lambda t: ""))
    monkeypatch.setattr(ta, "audit_day", lambda now=None: ("2026-10-08", None))
    monkeypatch.setattr(db, "count_pre_mars", lambda coll: 0)
    monkeypatch.setattr(db, "list_trades", lambda limit=0, include_pre_mars=False, with_ids=False: [])
    c = _owner()
    page = c.get("/trades?audit=1").text
    import re
    # both forms carry the audit day the page showed: "Correct all" and each row's Correct
    assert re.search(r'name="all_flagged" value="1">\s*<input type="hidden" name="ca_asof" value="2026-10-08\|">', page)
    assert re.search(r'name="id" value="[^"]+">\s*<input type="hidden" name="ca_asof" value="2026-10-08\|">', page)
    r = c.post("/trades/correct", data={"all_flagged": "1", "ca_asof": "2026-10-07|"},
               follow_redirects=False)
    assert r.status_code == 303 and "audit+changed" in r.headers["location"].replace("%20", "+")
    assert pos.qty == 100 and pos.entry_price == 320.16


@pytest.mark.parametrize("now,held", [
    (("2026-10-05", 11, 0), True),     # the session after 1 Oct (2 Oct holiday, 3-4 Oct closed)
    (("2026-09-29", 11, 0), False),    # two sessions before
    (("2026-10-06", 11, 0), False),    # two sessions after
])
def test_the_edge_window_counts_sessions_not_calendar_days(tmp_path, now, held):
    cfg = Config(state_dir=str(tmp_path))
    ca = [{"symbol": "BLSE", "exDate": "01-Oct-2026", "isin": "INE0NLT01010", "subject": "Bonus 1:1"}]
    pos = _pos()
    pos.entry_date = datetime(2026, 9, 28, 4, 0)
    daily = [{"date": d, "open": 320.0, "high": 330.0, "low": 315.0, "close": 322.0}
             for d in ("2026-09-25", "2026-09-28", "2026-09-29")]
    r = ta.audit_position(pos, lambda *a: daily, lambda *a: None, ca, cfg=cfg, now=_utc(*now))
    assert bool(r.get("correction_held")) is held


# ------------------------------------------- fix-round review, 14 Dec

@pytest.mark.parametrize("now", [("2026-10-06", 11, 0), ("2026-10-07", 11, 0)])
def test_a_holding_the_adjuster_already_restated_is_held_at_the_edge_too(book, tmp_path, now):
    """On an ex-date the 09:20 adjuster has normally restated the holding (qty
    200 at 160.08, key recorded) while Upstox may still serve the unadjusted
    candle. The edge hold must count that action too, or a Correct tap would
    rewrite the entry to the raw price on 200 shares (about the whole value)."""
    cfg = Config(state_dir=str(tmp_path))
    pos = _book(book)
    pos.qty, pos.entry_price, pos.ca_applied = 200, 160.08, ["BLSE|2026-10-06"]
    res = ta.audit_all(book, [], lambda *a: _raw_daily(), lambda *a: None, lambda s: BLSE_CA,
                       cfg=cfg, budget=0, now=_utc(*now))
    row = next(r for r in res["rows"] if r["kind"] == "open")
    assert "edge of today" in (row.get("correction_held") or "") and row["corrected"] is None
    cash0 = book.cash
    out = ta.apply_corrections(book, res, [row["id"]], cfg=cfg, force=True, now=_utc(*now))
    assert not out["done"] and pos.entry_price == 160.08 and book.cash == cash0
    t = _trade(ticker="BLSE.NS", qty=200, entry=160.08, exit_=161.0,
               entry_dt=datetime(2026, 10, 1, 4, 0), exit_dt=datetime(2026, 10, 6, 5, 0))
    t.ca_applied = ["BLSE|2026-10-06"]
    c = ta.audit_trade(t, lambda *a: _raw_daily(), lambda *a: None, BLSE_CA, cfg=cfg, now=_utc(*now))
    assert "edge of today" in (c.get("correction_held") or "")


def test_an_early_restated_holding_stays_held_after_its_ex_date_when_the_journal_shows_the_tap(book, tmp_path):
    """The old fault restated it on 1 Sep for a 6 Oct split (journal line). On
    8 Oct it is still held; the same holding with no such line (the adjuster's
    own restatement) is not."""
    cfg = Config(state_dir=str(tmp_path))
    pos = _book(book)
    pos.qty, pos.entry_price, pos.ca_applied = 200, 160.08, ["BLSE|2026-10-06"]
    run = lambda: next(r for r in ta.audit_all(book, [], lambda *a: _daily(), lambda *a: None,   # noqa: E731
                                               lambda s: BLSE_CA, cfg=cfg, budget=0,
                                               now=_utc("2026-10-08", 11, 0))["rows"]
                       if r["kind"] == "open")
    assert not run().get("correction_held")                     # the adjuster's restatement
    book.decision_journal.append({"ts": "2026-09-01T05:00:00", "action": "TRADE_PRICE_CORRECTED",
                                  "kind": "open", "ticker": "BLSE.NS",
                                  "corporate_action": [SPLIT_LABEL]})
    ta.clear_caches()
    row = run()
    assert row["ca_restated_early"] == ["BLSE|2026-10-06"] and "restated before its ex-date" in row["correction_held"]


def test_the_adjusters_own_restatement_at_the_open_is_not_called_an_early_tap(tmp_path):
    """An audit frozen at 09:14 on the ex-date that meets a holding the adjuster
    restated at 09:15 holds it for the edge, not as an early audit tap."""
    cfg = Config(state_dir=str(tmp_path))
    pos = _pos()
    pos.qty, pos.entry_price, pos.ca_applied = 200, 160.08, ["BLSE|2026-10-06"]
    r = ta.audit_position(pos, lambda *a: _raw_daily(), lambda *a: None, BLSE_CA, cfg=cfg,
                          asof=("2026-10-06", "2026-10-06"))
    assert not r.get("ca_restated_early") and "edge of today" in r["correction_held"]


def test_a_sub_share_consolidation_row_does_not_claim_the_adjuster_applies_it(book, tmp_path):
    cfg = Config(state_dir=str(tmp_path))
    pos = _book(book)
    pos.qty = 5
    cons = [{"symbol": "BLSE", "exDate": "06-Oct-2026", "isin": "INE0NLT01010",
             "subject": "Consolidation Of Shares From Rs 1/- Per Share To Rs 10/- Per Share"}]
    daily = [{**c, "open": c["open"] * 20, "high": c["high"] * 20, "low": c["low"] * 20,
              "close": c["close"] * 20} for c in _daily()]
    res = ta.audit_all(book, [], lambda *a: daily, lambda *a: None, lambda s: cons,
                       cfg=cfg, budget=0, now=_utc("2026-10-08", 10, 0))
    row = next(r for r in res["rows"] if r["kind"] == "open")
    assert "consolidation" in row["restate"]["why"] and "the same restatement" not in row["restate"]["why"]
    assert res["summary"]["held"] == 1 and res["summary"]["correctable"] == 0


def test_a_tap_from_a_page_read_on_the_same_audit_day_corrects(book, monkeypatch):
    from trading.engine import CA_REFETCH_DUE
    pos = _book(book)
    monkeypatch.setattr(ta, "upstox_fetchers",
                        lambda: (lambda *a: _daily(), lambda *a: None, lambda s: BLSE_CA, lambda t: ""))
    monkeypatch.setattr(ta, "audit_day", lambda now=None: ("2026-10-08", None))
    monkeypatch.setattr(db, "count_pre_mars", lambda coll: 0)
    monkeypatch.setattr(db, "list_trades", lambda limit=0, include_pre_mars=False, with_ids=False: [])
    monkeypatch.setattr(book, "save", lambda *a, **k: True)
    c = _owner()
    page = c.get("/trades?audit=1").text
    assert "if every correctable row were corrected" in page
    try:
        r = c.post("/trades/correct", data={"all_flagged": "1", "ca_asof": "2026-10-08|"},
                   follow_redirects=False)
        assert r.status_code == 303 and "corrected=1" in r.headers["location"]
        assert pos.qty == 200 and abs(pos.entry_price - 160.08) < 1e-6
    finally:
        CA_REFETCH_DUE.discard("BLSE.NS")
