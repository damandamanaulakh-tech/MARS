"""Row S24 (EXR-07): the owner's tap on /trades/correct restates the last
equity reading only when that reading was taken with the wrong fill in the
book. Real audit rows, both branches (open holding, closed trade)."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from trading.config import Config
from trading.paper import PaperPosition, Portfolio
from web import trade_audit as ta
from web.tests.test_trade_audit_fixes_2026_10_21 import _minute, _plain_daily, _trade


def _book(tmp_path):
    cfg = Config(state_dir=str(tmp_path), mode="nifty200_momentum")
    cfg.apply_mode_preset()
    p = Portfolio.fresh(cfg)
    p.cash = 50_000_000.0
    return cfg, p


def _tap(cfg, p, now):
    mins = {"2026-10-07": _minute("2026-10-07", {"10:30": 101.0})}
    res = ta.audit_all(p, [], lambda *a: _plain_daily(), lambda tk, d, i: mins.get(d) if i == 1 else None,
                       lambda s: [], cfg=cfg, budget=0)
    row = next(r for r in res["rows"] if r["flagged"])
    out = ta.apply_corrections(p, res, [row["id"]], cfg=cfg, now=now)
    assert len(out["done"]) == 1, out
    return [e for e in p.decision_journal if e["action"] == "TRADE_PRICE_CORRECTED"][-1]


@pytest.mark.parametrize("read_after,points", [(True, 2), (False, 1)])
@pytest.mark.parametrize("kind", ["wrong sale", "wrong holding"])
def test_only_a_reading_that_held_the_wrong_fill_is_restated(tmp_path, kind, read_after, points):
    cfg, p = _book(tmp_path)
    if kind == "wrong sale":
        t = _trade(ticker="TYPO.NS", qty=10_000, entry=100.0, exit_=250.0, reason="OWNER_SELL", costs=0.0)
        p.trades, booked = [t], t.exit_date
    else:
        pos = PaperPosition(ticker="TYPO.NS", qty=10_000, entry_price=250.0, entry_date=datetime(2026, 10, 7, 5, 0),
                            sector="IT", peak_price=250.0, entry_score=70.0, reasoning="f", stop_price=80.0,
                            target_price=300.0, mode="nifty200_momentum")
        p.positions, booked = {pos.ticker: pos}, pos.entry_date
        p.cash -= 2_500_000.0
    value = p.equity({})
    p.equity_history = [((booked + timedelta(hours=1 if read_after else -1)).isoformat(), value)]
    line = _tap(cfg, p, booked + timedelta(hours=2))
    assert len(p.equity_history) == points
    assert ("equity_point" in line["baselines_moved"]) is read_after
    if read_after:
        assert p.equity_history[-1][1] == pytest.approx(value + line["delta_cash"], abs=0.02)
