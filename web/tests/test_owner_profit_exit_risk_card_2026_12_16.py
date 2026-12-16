"""OWN-EXIT5-01 review (16 Dec): the /risk loss-halt card reads the same
count as the scan's decision - open now plus the holdings the owner's
one-time +5% order sold today - so it never shows a category halted while
the scan keeps buying it."""
from __future__ import annotations

from datetime import datetime

from trading.engine import OWNER_PROFIT_EXIT
from web import state
from web.tests.test_loss_halt_category_page_2026_10_21 import MOM, _client, _pos


def test_the_risk_card_counts_the_order_sales_back_like_the_scan():
    eng = state.engine()
    p = eng.portfolio
    t = eng.loss_tracker
    saved = (dict(p.positions), dict(p.owner_orders or {}), t.today, t.losses_today,
             dict(t.by_category), dict(t.open_by_category), state.cfg().loss_halt_scope)
    try:
        state.cfg().loss_halt_scope = "category"
        p.positions = {f"M{i}.NS": _pos(f"M{i}.NS", MOM) for i in range(5)}
        now = datetime.utcnow()
        t.today = now.date()
        t.losses_today = 2
        t.by_category = {MOM: 2}
        # 5 open + 2 lost alone: limit 2, halted. With the 15 the order sold
        # today counted back: limit max(2, ceil(10% of 22)) = 3, not halted.
        p.owner_orders = {OWNER_PROFIT_EXIT["id"]: {"state": "done", "sold": [
            {"ticker": f"S{i}.NS", "category": MOM, "at": now.isoformat()} for i in range(15)]}}
        n_book, by = eng.halt_book_counts(now.date())
        assert (n_book, by) == (20, {MOM: 20})
        html = _client().get("/risk").text
        card = html.split("CONSECUTIVE LOSS HALT")[1].split("MEASURED KELLY")[0]
        assert "OK — no category is halted." in card
        p.owner_orders = {}
        html = _client().get("/risk").text
        card = html.split("CONSECUTIVE LOSS HALT")[1].split("MEASURED KELLY")[0]
        assert "HALT ACTIVE for momentum" in card
    finally:
        (p.positions, p.owner_orders, t.today, t.losses_today, t.by_category,
         t.open_by_category, state.cfg().loss_halt_scope) = saved
