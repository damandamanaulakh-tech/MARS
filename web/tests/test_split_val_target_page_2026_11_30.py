"""VAL-16, the screen half (2026-11-30).

The Positions page prints, beside every valuation target, the base it came
from and the last re-mark's target. Before the repair a split left both at
the pre-split price - "VAL base Rs 1,234.50" under a stock now trading near
Rs 123 - and the engine's next re-mark made the live target match that wrong
number. Pinned here on the real page, with a real PaperPosition in the live
dict (the 2026-08-21 lesson: a fixture must model the live book's shape):

  * after the adjuster the chip shows the POST-split base and re-mark;
  * a position the OLD adjuster restated (valuation anchors left behind) is
    marked on its row - the engine no longer re-marks it, and a caveat that
    lives only in the journal is one the owner never sees;
  * a healthy position carries no such mark;
  * the restated target survives the JSON text, the Mongo hydrate and the
    save mirror (the save wrapper is really called);
  * the owner's AUDIT restatement (/trades/correct), the adjuster's second
    caller, restates a valuation target too.
"""
from __future__ import annotations

import json
from datetime import datetime

from fastapi.testclient import TestClient

from trading import corporate_actions as ca
from trading.paper import PaperPosition, Portfolio
from web import auth as auth_mod
from web import state
from web.main import app
from web.routes.positions import _target_source


def _owner() -> TestClient:
    c = TestClient(app)
    r = c.post("/login", data={"email": "owner@sourceborn.in",
                               "password": auth_mod._SEEDED_PWD},
               follow_redirects=False)
    assert r.status_code == 303
    return c


def _val_pos(ticker):
    pos = PaperPosition(ticker=ticker, qty=10, entry_price=1000.0,
                        entry_date=datetime(2026, 10, 5), sector="IT",
                        peak_price=1000.0, entry_score=70.0, reasoning="test",
                        mode="nifty200_momentum", stop_price=950.0,
                        target_price=1234.5)
    pos.val_target = {"source": "valuation", "base": 1234.5, "asof": "2026-10-02",
                      "verdict": "attractive", "family": "earnings", "t_entry": 1234.5,
                      "k_atr_target": 1250.0, "anchor_date": "2026-10-05",
                      "entry_fill_date": "2026-10-05",
                      "remarks": [{"month": "2026-10", "month_end": "2026-10-30",
                                   "target": 1200.0, "close": 1010.0}],
                      "last_remark_month": "2026-10", "exit_due": False}
    return pos


def _split(symbol):
    return {"symbol": symbol, "ex_date": "2026-11-04", "ratio": 10.0,
            "kind": "split", "subject": "Face Value Split From Rs 10/- To Rs 1/-"}


def test_the_target_source_reads_the_post_split_base_and_remark():
    pos = _val_pos("ZZSPLIT.NS")
    ca.apply_to_position(pos, _split("ZZSPLIT"))
    ts = _target_source(pos)
    assert ts["kind"] == "valuation"
    assert abs(ts["base"] - 123.45) < 1e-9
    assert abs(ts["remark_target"] - 120.0) < 1e-9
    assert ts["stale_actions"] == []


def test_the_positions_page_prints_the_restated_target_and_marks_a_stale_one():
    p = state.portfolio()
    fresh = _val_pos("ZZSPLIT.NS")                 # adjusted by the repaired adjuster
    ca.apply_to_position(fresh, _split("ZZSPLIT"))
    stale = _val_pos("ZZSTALE.NS")                 # what the old adjuster left behind
    stale.qty, stale.entry_price, stale.stop_price = 100, 100.0, 95.0
    stale.target_price = 123.45
    stale.ca_applied = ["ZZSTALE|2026-11-04"]
    plain = _val_pos("ZZPLAIN.NS")                 # never had a corporate action
    plain.target_price = 4321.0
    plain.val_target.update({"base": 4321.0, "t_entry": 4321.0})
    # set the same morning as the split, from the evening-before valuation:
    # may be on either basis - flagged for a look, NOT as "not re-marked"
    suspect = _val_pos("ZZSUSP.NS")
    suspect.qty, suspect.entry_price, suspect.stop_price = 100, 100.0, 95.0
    suspect.val_target.update({"source": "retarget", "asof": "2026-11-03",
                               "anchor_date": "2026-11-04"})
    suspect.ca_applied = ["ZZSUSP|2026-11-04"]
    added = {"ZZSPLIT.NS": fresh, "ZZSTALE.NS": stale, "ZZPLAIN.NS": plain,
             "ZZSUSP.NS": suspect}
    p.positions.update(added)
    try:
        r = _owner().get("/positions")
    finally:
        for t in added:
            p.positions.pop(t, None)
    assert r.status_code == 200
    html = r.text
    assert "val_target_marker" in html
    # the repaired position: the chip is on the new per-share basis
    assert "VAL base ₹123.45 · asof 2026-10-02 · attractive" in html
    assert "re-marked 2026-10 → ₹120.00" in html
    # the untouched position still prints its own numbers
    assert "VAL base ₹4,321.00 · asof 2026-10-02 · attractive" in html
    assert _target_source(plain)["stale_actions"] == []
    assert _target_source(plain)["suspect_actions"] == []
    # exactly ONE row is marked, and it names the action
    assert html.count("val_target_stale_marker") == 1
    assert 'data-val-target-stale="ZZSTALE|2026-11-04"' in html
    assert "target NOT re-marked" in html
    # ... and exactly ONE is flagged for a look, a different row
    assert html.count("val_target_suspect_marker") == 1
    assert 'data-val-target-suspect="ZZSUSP|2026-11-04"' in html
    assert "check this target" in html
    ts = _target_source(suspect)
    assert ts["stale_actions"] == [] and ts["suspect_actions"] == ["ZZSUSP|2026-11-04"]
    assert _target_source(stale)["suspect_actions"] == []


def test_a_position_without_a_valuation_target_is_never_marked_stale():
    pos = _val_pos("ZZKATR.NS")
    pos.val_target = {"source": "k_atr", "reason": "not_judged:unattractive",
                      "k_atr_target": 1250.0}
    pos.ca_applied = ["ZZKATR|2026-11-04"]
    assert _target_source(pos)["stale_actions"] == []
    pos.val_target = {}
    assert _target_source(pos)["stale_actions"] == []


def test_the_restated_target_survives_json_the_mongo_hydrate_and_the_save_mirror(
        tmp_path, monkeypatch):
    from web import db as history_db
    monkeypatch.setattr(history_db, "closed_history_policy", lambda: {})
    state.cfg()                                    # boot: save() is the mirror wrapper
    pos = _val_pos("ZZSPLIT.NS")
    ca.apply_to_position(pos, _split("ZZSPLIT"))
    assert pos.val_target["corporate_actions"] == [
        {"key": "ZZSPLIT|2026-11-04", "ex_date": "2026-11-04", "ratio": 10.0,
         "anchors_restated": True}]
    from trading.config import Config
    p2 = Portfolio.fresh(Config(state_dir=str(tmp_path)))
    # the hydrate, from a document that has really been through JSON text
    doc = json.loads(json.dumps(
        {"cash": 1.0, "positions": {pos.ticker: pos.to_dict()}}, default=str))
    state._hydrate_portfolio_from_mongo(p2, doc)
    back = p2.positions[pos.ticker]
    assert back.val_target == pos.val_target
    assert back.ca_applied == ["ZZSPLIT|2026-11-04"]
    assert ca.val_target_unrestated(back) == []
    # the save mirror: the wrapper is CALLED and what it sends is JSON-clean
    sent = {}
    monkeypatch.setattr(history_db, "is_connected", lambda: True)
    monkeypatch.setattr(history_db, "save_portfolio",
                        lambda d, doc_id="default": sent.update(d))
    p2.save()
    mirrored = sent["positions"][pos.ticker]
    assert mirrored["val_target"] == pos.val_target
    assert json.loads(json.dumps(mirrored["val_target"])) == pos.val_target
    # and the JSON file the book writes to disk reads back the same
    from trading.paper import Portfolio as _P
    again = _P.load_or_fresh(Config(state_dir=str(tmp_path)))
    assert again.positions[pos.ticker].val_target == pos.val_target


def test_the_owners_audit_restatement_restates_the_valuation_target_too(tmp_path):
    """/trades/correct -> trade_audit.apply_corrections calls the SAME
    adjuster, with no five-session limit. A split the daily job missed is
    applied by the owner weeks later; the valuation anchor must move then."""
    from trading.config import Config
    from web import trade_audit as ta
    split = ("Face Value Split (Sub-Division) - From Rs 10/- Per Share "
             "To Rs 5/- Per Share")
    rows = [{"symbol": "BLSE", "exDate": "06-Oct-2026", "isin": "INE0NLT01010",
             "subject": split}]
    daily = [{"date": d, "open": o, "high": h, "low": lo, "close": c} for d, o, h, lo, c in [
        ("2026-09-30", 161.5, 166.0, 160.55, 164.3), ("2026-10-01", 165.5, 167.4, 159.15, 161.0),
        ("2026-10-05", 162.5, 163.9, 158.0, 159.6), ("2026-10-06", 163.7, 164.0, 160.05, 160.9),
        ("2026-10-07", 158.3, 160.75, 156.5, 158.2), ("2026-10-08", 156.15, 160.8, 155.2, 157.55)]]
    cfg = Config(state_dir=str(tmp_path), mode="nifty200_momentum")
    cfg.apply_mode_preset()
    p = Portfolio.fresh(cfg)
    pos = PaperPosition(ticker="BLSE.NS", qty=100, entry_price=320.16,
                        entry_date=datetime(2026, 10, 1, 4, 5), sector="IT",
                        peak_price=330.0, entry_score=70.0, reasoning="f",
                        mode="nifty200_momentum", stop_price=304.15, target_price=384.19)
    pos.val_target = {"source": "valuation", "base": 384.19, "asof": "2026-09-30",
                      "verdict": "attractive", "family": "earnings", "t_entry": 384.19,
                      "k_atr_target": 390.0, "anchor_date": "2026-10-01",
                      "entry_fill_date": "2026-10-01", "remarks": [],
                      "last_remark_month": None, "exit_due": False}
    p.positions = {pos.ticker: pos}
    res = ta.audit_all(p, [], lambda *a: daily, lambda *a: None, lambda s: rows,
                       cfg=cfg, budget=0)
    out = ta.apply_corrections(p, res, [res["rows"][0]["id"]], cfg=cfg)
    assert len(out["done"]) == 1 and pos.qty == 200
    assert pos.ca_applied == ["BLSE|2026-10-06"]
    vt = pos.val_target
    assert abs(vt["t_entry"] - 384.19 / 2) < 1e-9 and abs(vt["base"] - 384.19 / 2) < 1e-9
    assert abs(vt["k_atr_target"] - 195.0) < 1e-9
    assert vt["corporate_actions"] == [
        {"key": "BLSE|2026-10-06", "ex_date": "2026-10-06", "ratio": 2.0,
         "anchors_restated": True}]
    # the route's own journal line says the anchor moved, as the engine's does
    line = [e for e in p.decision_journal if e["action"] == "TRADE_PRICE_CORRECTED"][-1]
    assert line["val_target_restated"] is True
    assert "the valuation target's own anchor ÷ 2" in line["why"]
    assert abs(pos.target_price - vt["t_entry"]) < 1e-9
    assert ca.val_target_unrestated(pos) == []
    assert _target_source(pos)["stale_actions"] == []
