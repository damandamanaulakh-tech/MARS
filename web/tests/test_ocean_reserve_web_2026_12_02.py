"""Owner order 2026-12-02 - the Ocean reserve on the live app.

"consider 5% of capital for this ... infect do in the app too", then "Kept
for Ocean dips" and "25 lac yes ... it can use full that time".

The order is applied once at start-up to the STORED settings (the
OWN-INTRA-02 pattern); the Config default stays 0 so tests, replays and
studies read the old gate. The dashboard's Reserved tile, the Settings form
and the MARS Den say what is held and why.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime

import pytest

from trading.config import Config
from trading.paper import PaperPosition, Portfolio
from web import db, market_panels as mp, state
from web.routes import settings_routes as sr

ACTION = "OCEAN_RESERVE_SET"


class _Store:
    """A settings store that remembers both documents, like the real one."""

    def __init__(self, hand_back=True):
        self.docs = {"default": {}, "migrations": {}}
        self.hand_back = hand_back

    def save(self, overrides, doc_id="default"):
        self.docs.setdefault(doc_id, {}).update(overrides)

    def load(self, doc_id="default"):
        if doc_id == "default" and not self.hand_back:
            return {}
        return dict(self.docs.get(doc_id, {}))


def _boot_store(monkeypatch, **kw):
    st = _Store(**kw)
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "save_settings", st.save)
    monkeypatch.setattr(db, "load_settings", st.load)
    monkeypatch.setattr(db, "load_settings_strict", st.load)
    return st


# ------------------------------------------------------------ start-up step

def test_the_order_is_stored_once_and_the_owner_governs_after(monkeypatch):
    st = _boot_store(monkeypatch)
    cfg = Config()
    book = Portfolio.fresh(cfg)
    assert (cfg.ocean_reserve_pct, cfg.ocean_max_positions) == (0.0, 8)
    assert state._migrate_ocean_reserve(cfg, book) is True
    assert cfg.ocean_reserve_pct == 0.05 and cfg.ocean_max_positions == 14
    assert st.docs["default"] == {"ocean_reserve_pct": 0.05, "ocean_max_positions": 14}
    assert st.docs["migrations"] == {state.OCEAN_RESERVE_MARKER: True}
    line = book.decision_journal[-1]
    assert line["action"] == ACTION
    assert line["from"] == {"ocean_reserve_pct": 0.0, "ocean_max_positions": 8}
    assert "applied once at start-up" in line["source"]
    # the owner changes it in Settings; no later boot undoes that
    cfg.ocean_reserve_pct = 0.03
    st.save({"ocean_reserve_pct": 0.03})
    n = len(book.decision_journal)
    assert state._migrate_ocean_reserve(cfg, book) is False
    assert cfg.ocean_reserve_pct == 0.03
    assert len(book.decision_journal) == n


def test_the_step_touches_only_the_two_ocean_numbers(monkeypatch):
    _boot_store(monkeypatch)
    cfg = Config()
    before = asdict(cfg)
    state._migrate_ocean_reserve(cfg, Portfolio.fresh(cfg))
    after = asdict(cfg)
    assert {k for k in before if before[k] != after[k]} == {
        "ocean_reserve_pct", "ocean_max_positions"}


def test_14_slots_use_the_pool_in_full_and_8_did_not():
    """The owner: "it can use full that time". 8 x Rs 1,68,750 = Rs 13.5 L
    of a Rs 25 L pool; 14 slots reach Rs 23.6 L, and 15 would pass it."""
    pool = state.OCEAN_RESERVE_ORDER["ocean_reserve_pct"] * 5_00_00_000.0
    ticket = Config().ocean_position_value
    slots = state.OCEAN_RESERVE_ORDER["ocean_max_positions"]
    assert 8 * ticket < pool
    assert slots * ticket <= pool < (slots + 1) * ticket


def test_no_database_configured_leaves_the_run_exactly_as_it_is(monkeypatch):
    cfg = Config()
    book = Portfolio.fresh(cfg)
    monkeypatch.setattr(db, "is_connected", lambda: False)
    monkeypatch.setattr(db, "mongo_expected", lambda: False)
    assert state._migrate_ocean_reserve(cfg, book) is False
    assert cfg.ocean_reserve_pct == 0.0 and book.decision_journal == []


def test_live_app_with_the_database_down_holds_the_order_for_the_run(monkeypatch):
    cfg = Config()
    book = Portfolio.fresh(cfg)
    monkeypatch.setattr(db, "is_connected", lambda: False)
    monkeypatch.setattr(db, "mongo_expected", lambda: True)
    assert state._migrate_ocean_reserve(cfg, book) is False
    assert cfg.ocean_reserve_pct == 0.05 and book.decision_journal == []
    # connected but not handed back: held for the run, no marker
    cfg.ocean_reserve_pct = 0.0
    st = _boot_store(monkeypatch, hand_back=False)
    assert state._migrate_ocean_reserve(cfg, book) is False
    assert cfg.ocean_reserve_pct == 0.05 and st.docs["migrations"] == {}
    # back: stored once, with its marker and its line
    st.hand_back = True
    assert state._migrate_ocean_reserve(cfg, book) is True
    assert st.docs["migrations"] == {state.OCEAN_RESERVE_MARKER: True}
    assert book.decision_journal[-1]["action"] == ACTION


def test_the_start_up_sequence_runs_the_step():
    import inspect
    src = inspect.getsource(state)
    boot = src[src.index("def _bootstrap"):]
    assert "_settle_book(_CFG, _PORTFOLIO)" in boot
    assert "_migrate_ocean_reserve(cfg, p)" in inspect.getsource(state._settle_book)


# ------------------------------------------------------------------ screens

def _book_with(cfg, momentum_rs, ocean_rs, cash):
    p = Portfolio.fresh(cfg)
    p.cash = cash
    for t, rs, tags in (("M.NS", momentum_rs, []), ("O.NS", ocean_rs, ["ocean"])):
        if rs:
            p.positions[t] = PaperPosition(
                ticker=t, qty=int(rs // 100), entry_price=100.0,
                entry_date=datetime(2026, 11, 1), sector="IT", peak_price=100.0,
                entry_score=70.0, reasoning="fixture",
                mode="nifty200_momentum", stop_price=95.0, target_price=120.0,
                tags=tags)
    return p


def test_the_reserved_tile_holds_the_pool_and_free_to_buy_matches_the_gate():
    """Book Rs 5 Cr: momentum Rs 4 Cr, Ocean Rs 5 L, cash Rs 95 L. Others may
    reach 95% of the book on their own cost and may not spend the Rs 20 L of
    the pool Ocean has left: Free to buy Rs 75 L, Reserved Rs 20 L."""
    cfg = Config()
    cfg.ocean_reserve_pct = 0.05
    p = _book_with(cfg, 4_00_00_000.0, 5_00_000.0, 95_00_000.0)
    prices = {"M.NS": 100.0, "O.NS": 100.0}
    f = mp.fund_summary(p, cfg, prices, kinds=["live"] * 2)
    hold = f["hold"]
    assert hold["ocean_pool"] == pytest.approx(25_00_000.0)
    assert hold["ocean_left"] == pytest.approx(20_00_000.0)
    assert hold["free"] == pytest.approx(75_00_000.0)
    assert hold["blocked"] == pytest.approx(20_00_000.0)
    assert hold["free"] + hold["blocked"] == pytest.approx(f["cash"])
    # no reserve: the tile is the old one
    cfg.ocean_reserve_pct = 0.0
    f0 = mp.fund_summary(p, cfg, prices, kinds=["live"] * 2)
    assert f0["hold"]["ocean_pool"] == 0.0
    assert f0["hold"]["free"] == pytest.approx(95_00_000.0)


def test_settings_lists_both_ocean_numbers_with_the_owner_order():
    rows = {r[0]: r for r in sr.EDITABLE_FIELDS}
    assert "ocean_reserve_pct" in rows and "ocean_max_positions" in rows
    assert rows["ocean_reserve_pct"][6] is True              # shown as a %
    assert "Kept for Ocean dips" in rows["ocean_reserve_pct"][5]
    # the Ocean share's hint says the reserve replaces it while set
    assert "REPLACES this share" in rows["budget_share_ocean"][5]
