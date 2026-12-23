"""OWNER ORDER 2026-12-02 (MARS Upgrade Table row Z14).

"Kindly remove 222 bar forever ... it will stop only with fund insufficient
rule from now" and "just remove the 222 bar; if anything get impacted, ask me".
"Three other number limits ... keep them as it is."

On 3 Dec at 03:27 IST the owner's Buy Desk screenshot showed most momentum
picks refused `max_positions_reached`: the ceiling was what stopped buying.
"""
from datetime import datetime

import pytest

from trading import risk as R
from trading.config import Config
from trading.paper import PaperPosition
from web import db, state

NOW = datetime(2026, 12, 3, 10, 0)


def _book(n, price=100.0, qty=1_000):
    return {f"H{i}.NS": PaperPosition(ticker=f"H{i}.NS", qty=qty, entry_price=price,
                                      entry_date=NOW, sector=f"S{i % 40}", peak_price=price,
                                      entry_score=70.0, reasoning="fixture", mode="nifty200_momentum")
            for i in range(n)}


def _cfg():
    c = Config(mode="nifty200_momentum")
    c.apply_mode_preset()
    c.cash_reserve_pct = 0.0
    c.category_budgets_enabled = False
    return c


def test_a_book_of_222_still_buys_when_the_money_is_there():
    cfg, held = _cfg(), _book(222)
    equity = 10_00_00_000.0
    ok, reason, qty = R.can_open(R.RiskState(cfg, equity), 5_00_00_000.0, equity, held,
                                 "NEW.NS", 1000.0, cfg, notional_override=1_50_000.0, when=NOW)
    assert ok and reason == "ok" and qty * 1000.0 >= 1_50_000.0
    assert reason != "max_positions_reached"


def test_money_still_stops_a_buy():
    cfg, held = _cfg(), _book(222)
    equity = 10_00_00_000.0
    ok, reason, qty = R.can_open(R.RiskState(cfg, equity), 50_000.0, equity, held,
                                 "NEW.NS", 1000.0, cfg, notional_override=1_50_000.0, when=NOW)
    assert not ok and qty == 0                   # under the Rs 1.5 L minimum of cash


def test_the_three_limits_the_owner_kept_are_unchanged():
    cfg = Config()
    assert cfg.max_sector_positions == 12
    assert cfg.intraday_max_positions == 10
    assert cfg.ocean_max_positions == 8           # stored 14 since 2 Dec (Ocean reserve)
    assert not hasattr(cfg, "max_positions")


def test_the_settings_page_no_longer_offers_the_ceiling():
    from web.routes.settings_routes import EDITABLE_FIELDS
    assert "max_positions" not in {row[0] for row in EDITABLE_FIELDS}


class _Store:
    def __init__(self, default=None, migrations=None):
        self.docs = {"default": dict(default or {}), "migrations": dict(migrations or {})}
        self.unset = []

    def load(self, doc_id="default"):
        return dict(self.docs.get(doc_id, {}))

    def save(self, values, doc_id="default"):
        self.docs.setdefault(doc_id, {}).update(values)
        return True

    def unset_keys(self, keys, doc_id="default"):
        self.unset.append(list(keys))
        for k in keys:
            self.docs.setdefault(doc_id, {}).pop(k, None)


def _store(monkeypatch, **kw):
    st = _Store(**kw)
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "save_settings", st.save)
    monkeypatch.setattr(db, "load_settings", st.load)
    monkeypatch.setattr(db, "load_settings_strict", st.load)
    monkeypatch.setattr(db, "unset_settings_keys", st.unset_keys)
    return st


def test_a_saved_222_is_cleared_once_and_never_again(monkeypatch):
    st = _store(monkeypatch, default={"max_positions": 222, "mode": "nifty200_momentum"})
    cfg = Config()
    setattr(cfg, "max_positions", 222)           # what applying the stored override did
    assert state._migrate_remove_position_ceiling(cfg) is True
    assert not hasattr(cfg, "max_positions")
    assert "max_positions" not in st.docs["default"]
    assert st.docs["default"]["mode"] == "nifty200_momentum"      # nothing else touched
    assert st.docs["migrations"] == {state.POSITION_CEILING_MARKER: True}
    assert state._migrate_remove_position_ceiling(cfg) is False   # the marker holds
    assert st.unset == [["max_positions"]]


def test_with_no_database_the_running_config_still_drops_it(monkeypatch):
    monkeypatch.setattr(db, "is_connected", lambda: False)
    cfg = Config()
    setattr(cfg, "max_positions", 80)
    assert state._migrate_remove_position_ceiling(cfg) is False
    assert not hasattr(cfg, "max_positions")
