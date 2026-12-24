"""Row S20 on the owner's screens: a split/bonus the price check has not
applied is shown on the Positions row, an owner sale at a price on the other
basis is refused with its own message, and the owner's audit never restates a
holding or a trade for an action the price check found not carried out."""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from trading import corporate_actions as ca
from trading.config import Config
from trading.paper import PaperPosition
from web import state, trade_audit as ta
from web.tests.test_trade_audit_2026_10_21 import BLSE_CA, _daily, _owner, _trade
from web.tests.test_trade_audit_fixes_2026_10_21 import _q, book  # noqa: F401

KEY = "BLSE|2026-10-06"


def _today_ist() -> date:
    return ca._ist_date(datetime.utcnow())


def _pos(**kw):
    d = dict(ticker="BLSE.NS", qty=100, entry_price=320.16, entry_date=datetime(2026, 10, 1, 4, 0),
             sector="IT", peak_price=330.0, entry_score=70.0, reasoning="f",
             stop_price=304.15, target_price=384.19, mode="nifty200_momentum")
    d.update(kw)
    return PaperPosition(**d)


@pytest.fixture(autouse=True)
def _clean():
    ta.clear_caches()
    yield
    ta.clear_caches()


# -------------------------------------------------------------- Positions --
@pytest.mark.parametrize("st, words", [
    ("waiting", "waiting for a price that shows a trade"),
    ("unconfirmed", "the price is still on the old basis"),
    ("duplicate", "held as a likely revised date"),
    ("expired", "not carried out"),
    ("duplicate_closed", "the same action as one already applied"),
    ("beyond", "moved by much more than this ratio"),
])
def test_the_positions_row_names_an_action_the_check_has_not_applied(book, st, words):
    pos = _pos()
    pos.ca_pending = {KEY: {"state": "waiting" if st == "beyond" else st, "beyond": st == "beyond", "ratio": 2.0, "ex_date": "2026-10-06",
                            "subject": "Bonus 1:1", "last": {"ref_price": 320.0, "ref_day": "2026-10-05",
                                                             "quote": 318.0}}}
    book.positions = {pos.ticker: pos}
    page = _owner().get("/positions").text
    assert f'data-ca-check="{st}"' in page and words in page and "ca_check_marker" in page
    # the hold is promised only while the action is open (review of 15 Dec)
    promise = "no sale, mark or check uses a price that already shows it"
    assert (promise in page) == (st in ("waiting", "unconfirmed", "duplicate", "beyond"))


def test_an_applied_action_shows_no_marker(book):
    pos = _pos()
    pos.ca_pending = {KEY: {"state": "applied", "ratio": 2.0, "ex_date": "2026-10-06"}}
    book.positions = {pos.ticker: pos}
    assert "data-ca-check=" not in _owner().get("/positions").text


# ------------------------------------------------------------ owner sale --
def _sessions():
    """The latest trading session up to today and the one before it (review of
    15 Dec: a calendar 'today' turned the test red on weekends and holidays)."""
    win = ca.recent_sessions(_today_ist())
    return win[0], win[1]


def test_an_owner_sale_on_the_other_basis_is_refused_with_its_own_message(book):
    ex, prev = _sessions()
    pos = _pos(entry_date=datetime(2026, 10, 1, 4, 0))
    pos.session_marks = {prev: 320.0}
    pos.ca_pending = {f"BLSE|{ex}": {"state": "unconfirmed", "ratio": 2.0,
                                    "ex_date": ex, "subject": "Bonus 1:1"}}
    book.positions = {pos.ticker: pos}
    r = _owner().post(f"/positions/{pos.ticker}/sell", data={"price": "160", "shown_qty": "100"},
                      follow_redirects=False)
    assert _q(r)["error"] == ["split_waiting"]
    assert pos.ticker in book.positions and book.positions[pos.ticker].qty == 100
    page = _owner().get(f"/positions?error=split_waiting&t={pos.ticker}").text
    assert 'data-split-waiting="1"' in page and "Nothing was sold" in page
    assert "within 30 minutes" not in page and "Upstox login" in page


def test_an_owner_sale_far_beyond_the_announced_ratio_has_its_own_message(book):
    """Row S7 part 2: only a part of the day's action on record."""
    ex, prev = _sessions()
    pos = _pos()
    pos.session_marks = {prev: 320.0}
    pos.ca_pending = {f"BLSE|{ex}": {"state": "waiting", "beyond": True, "ratio": 1.5, "ex_date": ex, "subject": "Bonus 1:2"}}
    book.positions = {pos.ticker: pos}
    r = _owner().post(f"/positions/{pos.ticker}/sell", data={"price": "107", "shown_qty": "100"}, follow_redirects=False)
    assert _q(r)["error"] == ["split_beyond"] and book.positions[pos.ticker].qty == 100
    page = _owner().get(f"/positions?error=split_beyond&t={pos.ticker}").text
    assert 'data-split-beyond="1"' in page and "Nothing was sold" in page and "08:57" in page


def test_an_owner_sale_at_an_old_price_on_the_day_of_the_restatement_has_its_own_message(book):
    ex, prev = _sessions()
    today = _today_ist().isoformat()
    pos = _pos(qty=200, entry_price=160.08, entry_date=datetime(2026, 10, 1, 4, 0))
    pos.ca_applied = [f"BLSE|{ex}"]
    pos.ca_pending = {f"BLSE|{ex}": {"state": "applied", "check": "confirmed", "ratio": 2.0,
                                    "ex_date": ex, "applied_day": today, "ref_price": 320.0,
                                    "ref_day": prev}}
    book.positions = {pos.ticker: pos}
    r = _owner().post(f"/positions/{pos.ticker}/sell", data={"price": "320", "shown_qty": "200"},
                      follow_redirects=False)
    assert _q(r)["error"] == ["split_old_price"]
    assert book.positions[pos.ticker].qty == 200
    page = _owner().get(f"/positions?error=split_old_price&t={pos.ticker}").text
    assert 'data-split-old-price="1"' in page and "sell again at a price on the" in page


def test_an_owner_sale_on_a_live_price_settles_the_action_first(book, monkeypatch):
    """Review of 15 Dec: the sale's own live quote was never shown to the
    price check, so an owner with a live price was refused all day."""
    from trading import quote_evidence as qe
    ex, prev = _sessions()
    pos = _pos(entry_date=datetime(2026, 10, 1, 4, 0))
    pos.session_marks = {prev: 320.0}
    pos.ca_pending = {f"BLSE|{ex}": {"state": "waiting", "ratio": 2.0, "ex_date": ex,
                                    "subject": "Bonus 1:1", "kind": "bonus", "symbol": "BLSE"}}
    book.positions = {pos.ticker: pos}
    now = datetime.utcnow()
    batch = qe.QuoteBatch({pos.ticker: 160.4}, evidence={pos.ticker: qe.make(160.4, "upstox", now)})
    monkeypatch.setattr(state, "marks", lambda tickers, max_age=None: (qe.QuoteBatch(dict(batch), evidence=dict(batch.evidence)), True))
    act = {"symbol": "BLSE", "ex_date": ex, "kind": "bonus", "ratio": 2.0, "subject": "Bonus 1:1",
           "isin": "", "source": "test"}
    monkeypatch.setattr("trading.corporate_actions.actions_for_many", lambda syms, *a: {"BLSE": [act]})
    r = _owner().post(f"/positions/{pos.ticker}/sell", data={}, follow_redirects=False)
    assert "error" not in _q(r), _q(r)
    assert pos.ticker not in book.positions
    sold = book.trades[-1]
    assert sold.qty == 200 and sold.exit_price < 161

# ------------------------------------------------------------- the audit --
def test_the_audit_never_restates_a_holding_judged_not_carried_out(tmp_path):
    cfg = Config(state_dir=str(tmp_path))
    now = datetime(2026, 12, 14, 5, 30)
    control = ta.audit_position(_pos(), lambda *a: _daily(), lambda *a: None, BLSE_CA, cfg=cfg, now=now)
    assert control["restate"]["qty"] == 200 and not control.get("correction_held")
    held = _pos()
    held.ca_pending = {KEY: {"state": "expired", "ratio": 2.0, "ex_date": "2026-10-06"}}
    r = ta.audit_position(held, lambda *a: _daily(), lambda *a: None, BLSE_CA, cfg=cfg, now=now)
    assert r["ca_not_carried"] == [KEY] and "not carried out" in r["correction_held"]
    assert r["corrected"] is None and r["delta_cash"] == 0.0
    # an action still being checked is not a verdict - and not the audit's to
    # restate either: the engine applies it when a price confirms it
    for st in ("waiting", "unconfirmed"):
        open_ = _pos()
        open_.ca_pending = {KEY: {"state": st, "ratio": 2.0, "ex_date": "2026-10-06"}}
        w = ta.audit_position(open_, lambda *a: _daily(), lambda *a: None, BLSE_CA, cfg=cfg, now=now)
        assert w["ca_open"] == [KEY] and "has not settled" in w["correction_held"]
        assert "not carried out" not in w["correction_held"]
    dup = _pos()
    dup.ca_pending = {KEY: {"state": "duplicate_closed", "ratio": 2.0, "ex_date": "2026-10-06"}}
    d = ta.audit_position(dup, lambda *a: _daily(), lambda *a: None, BLSE_CA, cfg=cfg, now=now)
    assert d["ca_duplicate"] == [KEY] and "same action" in d["correction_held"]


def test_the_audit_never_restates_a_trade_sold_while_judged_not_carried_out(tmp_path):
    cfg = Config(state_dir=str(tmp_path))
    now = datetime(2026, 12, 14, 5, 30)
    t = _trade(ticker="BLSE.NS", qty=100, entry=320.16, exit_=157.47, reason="STOP_LOSS",
               entry_dt=datetime(2026, 10, 1, 4, 0), exit_dt=datetime(2026, 10, 7, 5, 0))
    control = ta.audit_trade(t, lambda *a: _daily(), lambda *a: None, BLSE_CA, cfg=cfg, now=now)
    assert control["restate"] is not None and not control.get("correction_held")
    t.trade_evidence = {"exit": {"corporate_action_check": {KEY: {"state": "expired", "ratio": 2.0}}}}
    r = ta.audit_trade(t, lambda *a: _daily(), lambda *a: None, BLSE_CA, cfg=cfg, now=now)
    assert r["ca_not_carried"] == [KEY] and "not carried out" in r["correction_held"]


def test_a_trade_sold_while_the_action_was_open_is_named_for_it(tmp_path):
    cfg = Config(state_dir=str(tmp_path))
    now = datetime(2026, 12, 14, 5, 30)
    t = _trade(ticker="BLSE.NS", qty=100, entry=320.16, exit_=318.0, reason="OWNER_SELL",
               entry_dt=datetime(2026, 10, 1, 4, 0), exit_dt=datetime(2026, 10, 6, 5, 0))
    t.trade_evidence = {"exit": {"corporate_action_check": {KEY: {"state": "unconfirmed", "ratio": 2.0}}}}
    r = ta.audit_trade(t, lambda *a: _daily(), lambda *a: None, BLSE_CA, cfg=cfg, now=now)
    assert r["ca_open"] == [KEY] and "booked on the old share basis" in r["correction_held"]


def test_the_cached_audit_is_recomputed_when_the_price_check_changes_its_verdict():
    """Review of 15 Dec (completeness check): a row cached while the action was
    waiting outlived the verdict, and the tap restated a ruled-out split."""
    class P:
        trades, cash = [], 1000.0
    pos = _pos()
    pos.ca_pending = {KEY: {"state": "waiting", "ratio": 2.0, "ex_date": "2026-10-06"}}
    P.positions = {pos.ticker: pos}
    before = ta.book_signature(P, [])
    pos.ca_pending = {KEY: {"state": "unconfirmed", "ratio": 2.0, "ex_date": "2026-10-06"}}
    assert ta.book_signature(P, []) != before


def test_the_correct_tap_refuses_a_restatement_the_price_check_holds(tmp_path):
    cfg = Config(state_dir=str(tmp_path))
    now = datetime(2026, 12, 14, 5, 30)
    pos = _pos()
    row = ta.audit_position(pos, lambda *a: _daily(), lambda *a: None, BLSE_CA, cfg=cfg, now=now)
    assert row["restate"]["qty"] == 200 and not row.get("correction_held")

    class P:
        trades, cash, decision_journal = [], 1_000_000.0, []
        positions = {pos.ticker: pos}

        def save(self):
            pass
    pos.ca_pending = {KEY: {"state": "unconfirmed", "ratio": 2.0, "ex_date": "2026-10-06"}}
    out = ta.apply_corrections(P(), {"rows": [row], "ca_asof": row.get("ca_asof")}, [row["id"]],
                               cfg=cfg, now=now, force=True)
    assert out["done"] == [] and "has not settled" in out["refused"][0]["why"]
    assert pos.qty == 100 and pos.entry_price == 320.16


# ---------------------------------------------- review of 15 Dec, round 2 --
def _waiting_book(book, ex, prev, monkeypatch, px=160.0, executable=False):
    from trading import quote_evidence as qe
    pos = _pos(entry_price=320.0, entry_date=datetime(2026, 10, 1, 4, 0))
    pos.session_marks = {prev: 320.0}
    pos.last_mark = {"price": 320.0, "source": "quote_response",
                     "received_at": datetime.utcnow().isoformat() + "+00:00", "asof": None, "provider_time": None}
    pos.ca_pending = {f"BLSE|{ex}": {"state": "waiting", "ratio": 2.0, "ex_date": ex,
                                    "subject": "Bonus 1:1", "kind": "bonus", "symbol": "BLSE"}}
    book.positions = {pos.ticker: pos}
    src = "upstox" if executable else "yf_close"
    monkeypatch.setattr(state, "marks", lambda tickers, max_age=None: (
        qe.QuoteBatch({pos.ticker: px}, evidence={pos.ticker: qe.make(px, src, datetime.utcnow())}),
        executable))
    return pos


def test_the_screens_never_value_an_open_action_at_a_price_that_shows_it(book, monkeypatch):
    ex, prev = _sessions()
    pos = _waiting_book(book, ex, prev, monkeypatch)
    page = _owner().get("/positions").text
    assert 'data-pnl-pct="-50.00"' not in page and 'data-pnl-pct="0.00"' in page
    dash = _owner().get("/").text
    # the holding is valued at its last mark (100 x 320), not 100 x 160
    assert "32,000" in dash and "16,000" not in dash


def test_close_all_settles_the_action_with_its_own_live_price_first(book, monkeypatch):
    ex, prev = _sessions()
    pos = _waiting_book(book, ex, prev, monkeypatch, px=160.4, executable=True)
    act = {"symbol": "BLSE", "ex_date": ex, "kind": "bonus", "ratio": 2.0, "subject": "Bonus 1:1",
           "isin": "", "source": "test"}
    monkeypatch.setattr("trading.corporate_actions.actions_for_many", lambda syms, *a: {"BLSE": [act]})
    r = _owner().post("/positions/close-all", data={}, follow_redirects=False)
    assert pos.ticker not in book.positions, _q(r)
    assert book.trades[-1].qty == 200
