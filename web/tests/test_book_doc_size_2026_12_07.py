"""Row S51 (7 Dec 2026): the saved book document stays under 16 MiB.

Live fault: from 14:31 IST every book save was refused "DocumentTooLarge".
The saved document now leaves out two copies the database already holds once
their export is acknowledged - the price frames (validation.data_zlib_base64)
and the exit settings manifest (exit.validation_run) - and the running book in
memory is never changed. Every test here drives the real save wrapper.
"""
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace

import bson
import pytest

from trading import forward_validation as fv, validation as v
from trading.config import Config
from trading.paper import ClosedTrade, PaperPosition, Portfolio
from web import book_doc, db, state

NOW = datetime(2026, 12, 7, 9, 30)
BLOB = "Q" * 20_000


class Collection:
    def __init__(self):
        self.rows = {}

    def update_one(self, where, update, **kwargs):
        self.rows.setdefault(where["_id"], deepcopy(update["$setOnInsert"]))
        return SimpleNamespace(acknowledged=True)

    def find_one(self, where, *args):
        return self.rows.get(where["_id"])


def _evidence(trade_id, run_id):
    return {"schema": 1, "trade_id": trade_id,
            "entry": {"id": trade_id, "status": "bought",
                      "bar": {"interval": "5m", "status": "ready"},
                      "fill": {"price": 100.0, "qty": 10}},
            "validation": {"model": v.MODEL, "run": {"id": run_id}, "path": "scan",
                           "original_qty": 10, "data_sha256": "abc",
                           "data_zlib_base64": BLOB},
            "amendments": [], "amendments_omitted": 0}


def _pos(ticker, ev):
    return PaperPosition(ticker=ticker, qty=10, entry_price=100.0, entry_date=NOW,
                         sector="IT", peak_price=100.0, entry_score=80.0,
                         reasoning="fixture", mode="nifty200_momentum",
                         stop_price=95.0, target_price=120.0, trade_evidence=ev)


@pytest.fixture()
def store(monkeypatch, tmp_path):
    runs, events, docs = Collection(), Collection(), []
    monkeypatch.setattr(db, "_CONNECTED", True)
    monkeypatch.setattr(db, "_DB", SimpleNamespace(validation_runs=runs, validation_events=events))
    monkeypatch.setattr(db, "closed_history_policy", lambda: {})
    monkeypatch.setattr(db, "archive_journal", lambda rows: True)
    monkeypatch.setattr(db, "archive_trades", lambda rows: True)
    monkeypatch.setattr(db, "archive_trade_evidence", lambda ev: True)
    monkeypatch.setattr(db, "recovered_pending", lambda: False)
    monkeypatch.setattr(db, "save_portfolio", lambda doc, doc_id="default": docs.append(deepcopy(doc)) or True)
    monkeypatch.setattr(db, "LAST_WRITE_ERROR", None)
    monkeypatch.setattr(db, "LAST_BOOK_DOC", None)
    state._patch_portfolio_save_to_mirror_mongo()
    cfg = Config(state_dir=str(tmp_path))
    run = v.identity(cfg)
    runs.rows[run["id"]] = dict(run)          # the entry manifest is durable
    book = Portfolio(cfg=cfg, cash=1_00_000.0)
    book.positions["A.NS"] = _pos("A.NS", _evidence("tid-a", run["id"]))
    return SimpleNamespace(book=book, docs=docs, runs=runs, events=events, run=run, cfg=cfg)


def _doc_ev(doc, ticker):
    return doc["positions"][ticker]["trade_evidence"]


# ---------------------------------------------------------------- open positions

def test_the_saved_position_drops_the_prices_only_after_their_export(store):
    book = store.book
    ram = deepcopy(book.positions["A.NS"].trade_evidence)
    assert book.save() is True
    first = _doc_ev(store.docs[-1], "A.NS")
    # this save stages the entry event; it is exported after the save is acknowledged
    assert first["validation"]["data_zlib_base64"] == BLOB
    assert v.digest(["entry", "tid-a"]) in book.validation_state["seen"]
    assert book.save() is True
    second = _doc_ev(store.docs[-1], "A.NS")
    assert "data_zlib_base64" not in second["validation"]
    assert second["validation"]["data_offloaded"] is True
    # memory is never changed
    assert book.positions["A.NS"].trade_evidence == ram
    # and the database holds the prices, inside the exported entry event
    event = store.events.rows[v.digest(["entry", "tid-a"])]
    assert event["input_zlib_base64"]


def test_the_money_path_fields_stay_in_the_saved_position(store):
    book = store.book
    book.positions["A.NS"].ca_applied = ["A|2026-11-30"]
    book.save(); book.save()
    saved = store.docs[-1]["positions"]["A.NS"]
    assert saved["ca_applied"] == ["A|2026-11-30"]                         # split/bonus record
    assert {k: saved[k] for k in ("qty", "entry_price", "stop_price", "target_price")} == {
        "qty": 10, "entry_price": 100.0, "stop_price": 95.0, "target_price": 120.0}
    ev = _doc_ev(store.docs[-1], "A.NS")
    assert ev["trade_id"] == "tid-a"
    assert ev["entry"]["bar"] == {"interval": "5m", "status": "ready"}     # intraday trail
    assert ev["entry"]["fill"]["qty"] == 10                                  # fee basis
    kept = ev["validation"]
    assert kept["run"] == {"id": store.run["id"]} and kept["path"] == "scan"
    assert kept["original_qty"] == 10 and kept["data_sha256"] == "abc"


def test_a_refused_export_keeps_the_prices_in_the_saved_book(store, monkeypatch):
    monkeypatch.setattr(db, "save_validation_event", lambda event: False)
    book = store.book
    book.save(); book.save()
    assert _doc_ev(store.docs[-1], "A.NS")["validation"]["data_zlib_base64"] == BLOB


def test_a_restart_on_the_slim_copy_stages_no_slimmed_entry_and_still_exports_the_exit(store):
    book = store.book
    book.save(); book.save()
    slim_doc = store.docs[-1]
    again = Portfolio(cfg=store.cfg, cash=0.0)
    state._hydrate_portfolio_from_mongo(again, slim_doc)
    assert again.positions["A.NS"].trade_evidence["validation"]["data_offloaded"] is True
    # the entry key ages out of `seen` (it is trimmed to the newest 12,000)
    entry_key = v.digest(["entry", "tid-a"])
    again.validation_state["seen"] = [k for k in again.validation_state["seen"] if k != entry_key]
    fv.stage(again, datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc))
    assert entry_key not in again.validation_pending       # never a slimmed export
    assert again.validation_state["offloaded_not_staged"] == 1
    # the slim position closes: its exit is still exported
    pos = again.positions.pop("A.NS")
    ev = deepcopy(pos.trade_evidence)
    ev["exit"] = {"id": "exit-a", "validation_run": dict(store.run)}
    again.trades.append(ClosedTrade(ticker="A.NS", qty=10, entry_date=NOW, exit_date=NOW,
                                    entry_price=100.0, exit_price=110.0, gross_pnl=100.0,
                                    costs=1.0, net_pnl=99.0, reason="TAKE_PROFIT", sector="IT",
                                    entry_score=80.0, reasoning="fixture", mode="nifty200_momentum",
                                    trade_evidence=ev))
    fv.stage(again, datetime(2026, 12, 7, 10, 5, tzinfo=timezone.utc))
    assert v.digest(["exit", "tid-a", "exit-a"]) in again.validation_pending
    assert entry_key not in again.validation_pending


# ---------------------------------------------------------------- closed trades

def _close(book, run):
    pos = book.positions.pop("A.NS")
    ev = deepcopy(pos.trade_evidence)
    ev["exit"] = {"id": "exit-a", "gates": [{"name": "stop"}], "validation_run": dict(run)}
    book.trades.append(ClosedTrade(ticker="A.NS", qty=10, entry_date=NOW, exit_date=NOW,
                                   entry_price=100.0, exit_price=110.0, gross_pnl=100.0,
                                   costs=1.0, net_pnl=99.0, reason="TAKE_PROFIT", sector="IT",
                                   entry_score=80.0, reasoning="fixture", mode="nifty200_momentum",
                                   trade_evidence=ev))


def test_a_closed_trade_drops_the_manifest_only_after_its_exit_export(store):
    book = store.book
    book.save(); book.save()
    _close(book, store.run)
    ram = deepcopy(book.trades[-1].trade_evidence)
    book.save()
    staged = store.docs[-1]["trades"][-1]["trade_evidence"]
    assert staged["exit"]["validation_run"].get("settings")        # exit not yet exported
    assert "data_zlib_base64" not in staged["validation"]          # entry already exported
    book.save()
    saved = store.docs[-1]["trades"][-1]["trade_evidence"]
    assert saved["exit"]["validation_run"] == {"id": store.run["id"], "offloaded": True}
    assert saved["exit"]["gates"] == [{"name": "stop"}]            # the trade check still reads it
    assert book.trades[-1].trade_evidence == ram                    # memory unchanged
    assert store.runs.rows[store.run["id"]]                         # the manifest is durable


def test_the_manifest_leaves_the_saved_trade_only_once_the_database_holds_it(store):
    """Review of 7 Dec: the exit run is its own manifest (exit settings differ
    from the entry's), NOT stored beforehand. The saved trade keeps it whole
    until the export has stored it, then keeps only its id."""
    exit_cfg = Config(state_dir=store.cfg.state_dir, mode="swing")
    exit_cfg.apply_mode_preset()
    exit_run = v.identity(exit_cfg)
    assert exit_run["id"] != store.run["id"] and exit_run["id"] not in store.runs.rows
    book = store.book
    book.save(); book.save()
    _close(book, exit_run)
    book.save()
    assert store.docs[-1]["trades"][-1]["trade_evidence"]["exit"]["validation_run"].get("settings")
    assert store.runs.rows[exit_run["id"]]["settings"] == exit_run["settings"]   # stored by the export
    book.save()
    saved = store.docs[-1]["trades"][-1]["trade_evidence"]["exit"]["validation_run"]
    assert saved == {"id": exit_run["id"], "offloaded": True}


def test_a_manifest_the_database_refused_stays_in_the_saved_trade(store, monkeypatch):
    exit_cfg = Config(state_dir=store.cfg.state_dir, mode="swing")
    exit_cfg.apply_mode_preset()
    exit_run = v.identity(exit_cfg)
    book = store.book
    book.save(); book.save()
    real = db.save_validation_event

    def refuse_manifests(event):
        if event.get("kind") == "manifest":
            return False
        return real(event)
    monkeypatch.setattr(db, "save_validation_event", refuse_manifests)
    _close(book, exit_run)
    book.save(); book.save(); book.save()
    saved = store.docs[-1]["trades"][-1]["trade_evidence"]["exit"]["validation_run"]
    assert saved.get("settings") == exit_run["settings"]
    assert exit_run["id"] not in store.runs.rows


def test_slim_evidence_never_touches_its_input():
    run = {"id": "r1", "settings": {"x": 1}}
    ev = _evidence("t1", "r1")
    ev["exit"] = {"id": "e1", "validation_run": run}
    before = deepcopy(ev)
    seen = {v.digest(["entry", "t1"]), v.digest(["exit", "t1", "e1"])}
    out, dropped = book_doc.slim_evidence(ev, seen)
    assert ev == before
    assert dropped == {"prices": len(BLOB), "manifest": 1}
    assert out["exit"]["validation_run"] == {"id": "r1", "offloaded": True}
    same, none = book_doc.slim_evidence(ev, set())
    assert same is ev and none == {}


# ---------------------------------------------------------------- size readout

def test_the_size_readout_matches_the_driver_encoding(store):
    store.book.save()
    info = db.status()["book_doc"]
    assert info["bytes"] == len(bson.encode(store.docs[-1]))
    assert info["largest"][0]["part"] in store.docs[-1]
    assert info["near_limit"] is False and info["limit_mib"] == 16


def test_a_save_over_the_limit_names_its_largest_parts(store, monkeypatch):
    big = {"bytes": book_doc.LIMIT_BYTES + 1,
           "parts": {"positions": book_doc.LIMIT_BYTES - 10, "trades": 9}, "positions_evidence": 1}
    monkeypatch.setattr(book_doc, "measure", lambda doc: big)

    def refused(doc, doc_id="default"):
        db.portfolio_write_failed("DocumentTooLarge: 'update' command document too large")
        return False
    monkeypatch.setattr(db, "save_portfolio", refused)
    monkeypatch.setattr(db, "mongo_expected", lambda: True)
    assert store.book.save() is False
    assert db.LAST_WRITE_ERROR.startswith("DocumentTooLarge: the saved book is 16.0 MiB")
    assert "positions 16.0 MiB" in db.LAST_WRITE_ERROR
    assert db.status()["entry_block_reason"] == "portfolio_save_failed"
