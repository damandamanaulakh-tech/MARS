"""Row S23 (EXR-06) review, 16 Dec: on a held stock's split/bonus ex-date,
before the action is applied, the owner's screens use the same rule as the
engine (no false loss from a price already on the new basis), and an owner
sale that meets it gets its own message."""
from __future__ import annotations

from datetime import datetime

from trading import corporate_actions as ca
from trading import quote_evidence as qe
from web import state
from web.tests.test_ca_price_check_page_2026_12_15 import _pos, _today_ist
from web.tests.test_trade_audit_2026_10_21 import _owner
from web.tests.test_trade_audit_fixes_2026_10_21 import _q, book  # noqa: F401


def _due_today(monkeypatch, subject):
    ex = _today_ist()
    rows = ca.parse_rows([{"symbol": "BLSE", "exDate": ex.strftime("%d-%b-%Y"), "subject": subject,
                           "series": "EQ"}])
    monkeypatch.setattr("trading.corporate_actions.actions_for_many",
                        lambda syms: {"BLSE": [r for r in rows if r["symbol"] == "BLSE"]})
    state.engine()._ca_rows_cache = None
    return ex


def _quoted(monkeypatch, pos, px, executable=False):
    src = "upstox" if executable else "yf_close"
    monkeypatch.setattr(state, "marks", lambda tickers, max_age=None: (
        qe.QuoteBatch({pos.ticker: px}, evidence={pos.ticker: qe.make(px, src, datetime.utcnow())}),
        executable))


def test_the_screens_show_no_false_loss_from_a_price_already_on_the_new_basis(book, monkeypatch):
    _due_today(monkeypatch, "Bonus 1:2")
    pos = _pos(qty=1000, entry_price=1000.0, entry_date=datetime(2026, 10, 1, 4, 0))
    pos.last_mark = {"price": 1000.0, "source": "quote_response",
                     "received_at": datetime.utcnow().isoformat() + "+00:00", "asof": None, "provider_time": None}
    book.positions = {pos.ticker: pos}
    _quoted(monkeypatch, pos, 666.67)
    page = _owner().get("/positions").text
    assert 'data-pnl-pct="-33.33"' not in page and 'data-pnl-pct="0.00"' in page
    dash = _owner().get("/").text
    assert "10,00,000" in dash and "6,66,670" not in dash


def test_an_owner_sale_on_a_split_due_today_and_not_applied_has_its_own_message(book, monkeypatch):
    # a consolidation that would leave less than one share is never applied
    _due_today(monkeypatch, "Consolidation Of Shares From Rs 1/- Per Share To Rs 10/- Per Share")
    pos = _pos(qty=5, entry_price=1000.0, entry_date=datetime(2026, 10, 1, 4, 0))
    book.positions = {pos.ticker: pos}
    _quoted(monkeypatch, pos, 10000.0, executable=True)
    r = _owner().post(f"/positions/{pos.ticker}/sell", data={"price": "", "shown_qty": "5"},
                      follow_redirects=False)
    assert _q(r)["error"] == ["split_due_today"]
    assert pos.ticker in book.positions and book.positions[pos.ticker].qty == 5
    page = _owner().get(f"/positions?error=split_due_today&t={pos.ticker}").text
    assert 'data-split-due-today="1"' in page and "nothing was sold" in page and "is applied, and" not in page


def test_close_all_names_a_split_due_today_and_not_applied(book, monkeypatch):
    _due_today(monkeypatch, "Consolidation Of Shares From Rs 1/- Per Share To Rs 10/- Per Share")
    pos = _pos(qty=5, entry_price=1000.0, entry_date=datetime(2026, 10, 1, 4, 0))
    book.positions = {pos.ticker: pos}
    _quoted(monkeypatch, pos, 10000.0, executable=True)
    _owner().post("/positions/close-all", data={}, follow_redirects=False)
    assert pos.ticker in book.positions
    line = [e for e in book.decision_journal if e.get("action") == "CLOSE_ALL"][-1]
    assert any("due today is not applied" in x for x in line["left_open"]), line["left_open"]
    assert not any("is still on the old share basis" in x for x in line["left_open"])
