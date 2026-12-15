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
    ("waiting", "waiting for a price to confirm it"),
    ("unconfirmed", "did not move by the ratio"),
    ("expired", "not carried out"),
    ("unchecked", "never priced in its window"),
])
def test_the_positions_row_names_an_action_the_check_has_not_applied(book, st, words):
    pos = _pos()
    pos.ca_pending = {KEY: {"state": st, "ratio": 2.0, "ex_date": "2026-10-06",
                            "subject": "Bonus 1:1", "last": {"ref_price": 320.0, "ref_day": "2026-10-05",
                                                             "quote": 318.0}}}
    book.positions = {pos.ticker: pos}
    page = _owner().get("/positions").text
    assert f'data-ca-check="{st}"' in page and words in page and "ca_check_marker" in page


def test_an_applied_action_shows_no_marker(book):
    pos = _pos()
    pos.ca_pending = {KEY: {"state": "applied", "ratio": 2.0, "ex_date": "2026-10-06"}}
    book.positions = {pos.ticker: pos}
    assert "data-ca-check=" not in _owner().get("/positions").text


# ------------------------------------------------------------ owner sale --
def test_an_owner_sale_on_the_other_basis_is_refused_with_its_own_message(book):
    today = _today_ist()
    prev = [d for d in ca.recent_sessions(today) if d < today.isoformat()][0]
    pos = _pos(entry_date=datetime(2026, 10, 1, 4, 0))
    pos.session_marks = {prev: 320.0}
    pos.ca_pending = {f"BLSE|{today.isoformat()}": {"state": "unconfirmed", "ratio": 2.0,
                                                     "ex_date": today.isoformat(), "subject": "Bonus 1:1"}}
    book.positions = {pos.ticker: pos}
    r = _owner().post(f"/positions/{pos.ticker}/sell", data={"price": "160", "shown_qty": "100"},
                      follow_redirects=False)
    assert _q(r)["error"] == ["split_waiting"]
    assert pos.ticker in book.positions and book.positions[pos.ticker].qty == 100
    page = _owner().get(f"/positions?error=split_waiting&t={pos.ticker}").text
    assert 'data-split-waiting="1"' in page and "Nothing was sold" in page


# ------------------------------------------------------------- the audit --
def test_the_audit_never_restates_a_holding_judged_not_carried_out(tmp_path):
    cfg = Config(state_dir=str(tmp_path))
    now = datetime(2026, 12, 14, 5, 30)
    control = ta.audit_position(_pos(), lambda *a: _daily(), lambda *a: None, BLSE_CA, cfg=cfg, now=now)
    assert control["restate"]["qty"] == 200 and not control.get("correction_held")
    held = _pos()
    held.ca_pending = {KEY: {"state": "unconfirmed", "ratio": 2.0, "ex_date": "2026-10-06"}}
    r = ta.audit_position(held, lambda *a: _daily(), lambda *a: None, BLSE_CA, cfg=cfg, now=now)
    assert r["ca_not_carried"] == [KEY] and "not carried out" in r["correction_held"]
    assert r["corrected"] is None and r["delta_cash"] == 0.0
    # waiting is not a verdict: the audit offers the restatement as before
    waiting = _pos()
    waiting.ca_pending = {KEY: {"state": "waiting", "ratio": 2.0, "ex_date": "2026-10-06"}}
    w = ta.audit_position(waiting, lambda *a: _daily(), lambda *a: None, BLSE_CA, cfg=cfg, now=now)
    assert not w.get("correction_held")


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
