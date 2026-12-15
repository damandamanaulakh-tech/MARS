"""Row S21 on the owner's screens: an action applied on the company's ratio
with no price on the new basis seen yet is shown on its Positions row, and an
owner sale at the old price is refused as a price from before the restatement."""
from __future__ import annotations

from datetime import datetime

from trading import corporate_actions as ca
from trading.paper import PaperPosition
from web.tests.test_ca_price_check_page_2026_12_15 import _sessions, _clean  # noqa: F401
from web.tests.test_trade_audit_2026_10_21 import _owner
from web.tests.test_trade_audit_fixes_2026_10_21 import _q, book  # noqa: F401


def _unproven(ex, prev):
    pos = PaperPosition(ticker="BLSE.NS", qty=450, entry_price=586.67, entry_date=datetime(2026, 10, 1, 4, 0),
                        sector="IT", peak_price=603.33, entry_score=70.0, reasoning="f",
                        stop_price=557.33, target_price=704.0, mode="nifty200_momentum")
    pos.ca_applied = [f"BLSE|{ex}"]
    pos.ca_pending = {f"BLSE|{ex}": {"state": "applied", "check": "not_decisive", "ratio": 1.5,
                                    "ex_date": ex, "subject": "Bonus 1:2", "applied_day": ex,
                                    "ref_price": 905.0, "ref_day": prev}}
    return pos


def test_the_row_names_an_action_waiting_for_a_price_on_the_new_basis(book):
    ex, prev = _sessions()
    pos = _unproven(ex, prev)
    book.positions = {pos.ticker: pos}
    page = _owner().get("/positions").text
    assert 'data-ca-check="unproven"' in page and "waiting for a price on the new basis" in page
    pos.ca_pending = {k: {**v, "proven_at": "x"} for k, v in pos.ca_pending.items()}
    assert 'data-ca-check="unproven"' not in _owner().get("/positions").text


def test_an_owner_sale_at_the_old_price_is_refused_as_from_before_the_restatement(book):
    ex, prev = _sessions()
    pos = _unproven(ex, prev)
    book.positions = {pos.ticker: pos}
    r = _owner().post(f"/positions/{pos.ticker}/sell", data={"price": "905", "shown_qty": "450"},
                      follow_redirects=False)
    assert _q(r)["error"] == ["split_old_price"] and book.positions[pos.ticker].qty == 450
    # a price on the new basis sells
    r = _owner().post(f"/positions/{pos.ticker}/sell", data={"price": "600", "shown_qty": "450"},
                      follow_redirects=False)
    assert "error" not in _q(r) and pos.ticker not in book.positions


def test_a_live_old_price_is_refused_as_on_the_old_basis_not_as_unsettled(book, monkeypatch):
    """Review of 15 Dec: the live-price Sell mapped an 'unproven' hold to the
    split_waiting banner, which says the opposite (the price shows a split the
    holding lacks)."""
    from trading import quote_evidence as qe
    from web import state
    ex, prev = _sessions()
    pos = _unproven(ex, prev)
    book.positions = {pos.ticker: pos}
    now = datetime.utcnow()
    monkeypatch.setattr(state, "marks", lambda tickers, max_age=None: (
        qe.QuoteBatch({pos.ticker: 905.0}, evidence={pos.ticker: qe.make(905.0, "upstox", now)}), True))
    r = _owner().post(f"/positions/{pos.ticker}/sell", data={}, follow_redirects=False)
    assert _q(r)["error"] == ["split_old_price"] and pos.ticker in book.positions
    page = _owner().get(f"/positions?error=split_old_price&t={pos.ticker}").text
    assert "still on the old share basis" in page and "Today's" not in page
    r = _owner().post("/positions/close-all", data={}, follow_redirects=False)
    assert pos.ticker in book.positions


def test_the_row_tooltip_describes_the_hold_not_the_s20_check(book):
    ex, prev = _sessions()
    pos = _unproven(ex, prev)
    book.positions = {pos.ticker: pos}
    page = _owner().get("/positions").text
    assert "applied on the company&#39;s announced ratio" in page or "applied on the company's announced ratio" in page
    assert "Until it is settled nothing is restated" not in page
    pos.ca_pending = {k: {**v, "suspect_at": "x"} for k, v in pos.ca_pending.items()}
    assert 'data-ca-check="suspect"' in _owner().get("/positions").text
