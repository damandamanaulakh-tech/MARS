"""Row S22 on the STORE side (owner 15 Dec: "Also rewrite stored history";
owner rule S7: the company's own ratio): every write of a stored daily history
puts a held stock's split/bonus on one share basis first, from the app's own
evidence, and records what it did on the doc; the app keeps its own copy of a
held stock's closes before an ex-date; the record rides the book both ways;
the Positions row says what was done."""
from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from trading import corporate_actions as tca
from trading import history_basis as hb
from trading.history_store import df_to_records, records_to_df, top_up_history
from trading.paper import PaperPosition
from web import db, scheduler, state
from web.tests.test_corporate_actions_jobs_2026_10_21 import held  # noqa: F401

T = "2026-12-14"
KEY = "BLSE|" + T


def _clean(end=T, n=400, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(end=end, periods=n)
    c = 160.0 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c,
                         "Volume": np.full(n, 1e6)}, index=idx).astype("float32")


def _raw(clean, r=2.0):
    out = clean.copy()
    pre = out.index < pd.Timestamp(T)
    out.loc[pre, ["Open", "High", "Low", "Close"]] *= r
    out.loc[pre, "Volume"] /= r
    return out


def _applied(p, pos, ratio=2.0):
    pos.ca_applied = [KEY]
    pos.ca_pending = {KEY: {"state": "applied", "ratio": ratio, "ex_date": T, "check": "confirmed",
                            "applied_day": T, "subject": "Bonus 1:1", "kind": "bonus"}}
    p.positions = {pos.ticker: pos}


def _copy_into(p, raw, ratio=2.0):
    cp, _ = hb.update_copy(None, "BLSE.NS", T, ratio, raw[raw.index < pd.Timestamp(T)])
    p.history_basis = {"copies": {KEY: cp}}


class _Broker:
    def __init__(self, frame):
        self.frame = frame

    def get_daily_candles(self, key, start, end):
        f = self.frame
        return f[(f.index >= pd.Timestamp(start)) & (f.index <= pd.Timestamp(end))]


def _topup(store, frame, normalize):
    return top_up_history(_Broker(frame), {"BLSE.NS": "K"}, load_doc=store.get,
                          save_doc=lambda d: store.__setitem__(d["_id"], d),
                          today=date(2026, 12, 15), fresh_within_days=0, normalize=normalize)


@pytest.fixture()
def clean_basis(held):
    p, pos = held
    saved = dict(getattr(p, "history_basis", None) or {})
    tca.set_store_reader(lambda syms: [])
    yield p, pos
    p.history_basis = saved
    tca.set_store_reader(None)


def test_the_top_up_restates_a_held_stock_from_its_copy_and_stamps_the_doc(clean_basis):
    """The T+1 08:30 merge: Upstox served the first post-split day while its
    older days are still raw. With the app's own copy, the saved doc is on the
    new basis and says so."""
    p, pos = clean_basis
    clean = _clean()
    raw = _raw(clean)
    _applied(p, pos)
    _copy_into(p, raw)
    store = {"BLSE.NS": df_to_records("BLSE.NS", raw[raw.index < pd.Timestamp(T)])}
    lines = []
    summ = _topup(store, raw, scheduler._history_basis_normalizer("test", lines))
    assert summ["ok"] == 1
    doc = store["BLSE.NS"]
    got = records_to_df(doc)
    assert np.allclose(got["Close"].to_numpy(), clean["Close"].to_numpy(), rtol=1e-4)
    st = doc["basis"]["keys"][KEY]
    assert st["state"] == "restated" and st["from"] == hb._days(clean)[0]
    line, = [x for x in lines if x["action"] == "HISTORY_BASIS_STORED"]
    assert line["restated"] > 0 and line["where"] == "test"


def test_without_same_day_evidence_the_store_is_not_written_from_a_guess(clean_basis):
    """No copy and no marks: the write never reads a basis from the step
    itself (that inference stays on the read side, every pass)."""
    p, pos = clean_basis
    clean = _clean()
    raw = _raw(clean)
    _applied(p, pos)
    p.history_basis = {}
    store = {"BLSE.NS": df_to_records("BLSE.NS", raw[raw.index < pd.Timestamp(T)])}
    _topup(store, raw, scheduler._history_basis_normalizer("test", []))
    got = records_to_df(store["BLSE.NS"])
    assert np.allclose(got["Close"].to_numpy(), raw["Close"].to_numpy(), rtol=1e-4)
    assert store["BLSE.NS"]["basis"]["keys"][KEY]["state"] == "undecided"
    assert "from" not in store["BLSE.NS"]["basis"]["keys"][KEY]


def test_a_stock_no_one_holds_and_never_stamped_is_saved_exactly_as_before(clean_basis):
    p, pos = clean_basis
    p.positions = {}
    old = _clean(end="2026-12-10")
    new = _clean(end=T)
    store = {"BLSE.NS": df_to_records("BLSE.NS", old)}
    _topup(store, new, scheduler._history_basis_normalizer("test", []))
    plain = {"BLSE.NS": df_to_records("BLSE.NS", old)}
    _topup(plain, new, None)
    assert store == plain and "basis" not in store["BLSE.NS"]


def test_a_stamped_doc_keeps_its_new_basis_after_the_holding_is_sold(clean_basis):
    """A raw window downloaded later (VRLLOG: Upstox never re-based) over a
    restated doc: the raw days are put on the basis already stored."""
    p, pos = clean_basis
    p.positions = {}
    clean = _clean()
    stamp = {"keys": {KEY: {"ratio": 2.0, "ex_date": T, "boundary": T, "state": "restated",
                            "from": hb._days(clean)[0]}}}
    store = {"BLSE.NS": df_to_records("BLSE.NS", clean.iloc[:-1], basis=stamp)}
    lines = []
    _topup(store, _raw(clean), scheduler._history_basis_normalizer("test", lines))
    got = records_to_df(store["BLSE.NS"])
    assert np.allclose(got["Close"].to_numpy(), clean["Close"].to_numpy(), rtol=1e-4)
    assert store["BLSE.NS"]["basis"] == stamp
    assert lines and lines[0]["stamp_divided"] > 0


def test_the_0850_job_copies_the_closes_before_an_ex_date_ahead(clean_basis, monkeypatch):
    p, pos = clean_basis
    p.positions = {pos.ticker: pos}
    p.history_basis = {}
    raw = _raw(_clean(end="2026-12-10"))
    row = {"symbol": "BLSE", "exDate": "14-Dec-2026", "subject": "Bonus 1:1", "series": "EQ"}
    tca.set_store_reader(lambda syms: [row] if "BLSE" in syms else [])
    monkeypatch.setattr(db, "history_docs", lambda names, rows=0: {"BLSE.NS": df_to_records("BLSE.NS", raw)})
    monkeypatch.setattr(scheduler, "_ist_today_iso", lambda: "2026-12-11")
    lines = scheduler._preex_copy_step(p, "08:50")
    cp = p.history_basis["copies"][KEY]
    assert cp["last"] == "2026-12-10" and len(cp["closes"]) == len(raw)
    assert [x["action"] for x in lines] == ["PRE_EX_HISTORY_COPIED"]
    # on the ex-date itself nothing is taken: the 08:30 top-up may already hold re-based days
    p.history_basis = {}
    monkeypatch.setattr(scheduler, "_ist_today_iso", lambda: T)
    assert scheduler._preex_copy_step(p, "08:50") == [] and not p.history_basis.get("copies")


def test_the_top_up_on_the_ex_date_copies_from_the_doc_it_replaces(clean_basis):
    """Critic hole 10: a holding bought the day before the ex-date has no 08:50
    copy; the ex-date's top-up keeps the days of the doc written before it."""
    p, pos = clean_basis
    p.positions = {pos.ticker: pos}
    p.history_basis = {}
    raw = _raw(_clean(end="2026-12-11"))
    row = {"symbol": "BLSE", "exDate": "14-Dec-2026", "subject": "Bonus 1:1", "series": "EQ"}
    tca.set_store_reader(lambda syms: [row] if "BLSE" in syms else [])
    store = {"BLSE.NS": df_to_records("BLSE.NS", raw)}
    newer = _clean(end="2026-12-14")               # the 08:30 download, already re-based
    lines = []
    top_up_history(_Broker(newer), {"BLSE.NS": "K"}, load_doc=store.get,
                   save_doc=lambda d: store.__setitem__(d["_id"], d), today=date(2026, 12, 14),
                   fresh_within_days=0,
                   normalize=scheduler._history_basis_normalizer("daily_topup", lines, today_iso=T))
    cp = p.history_basis["copies"][KEY]
    assert cp["last"] == "2026-12-11" and cp["closes"]["2026-12-11"][1] == "raw"
    assert cp["closes"]["2026-12-11"][0] == pytest.approx(float(raw["Close"].iloc[-1]), rel=1e-4)


def test_the_refetch_puts_its_replacement_on_one_basis(clean_basis, monkeypatch):
    p, pos = clean_basis
    clean = _clean()
    raw = _raw(clean)
    _applied(p, pos)
    _copy_into(p, raw)
    saved = []
    monkeypatch.setattr(db, "save_history_doc", lambda doc: saved.append(doc))
    monkeypatch.setattr(db, "load_history_doc", lambda t, strict=False: None)
    import trading.brokers.upstox_instruments as ui
    monkeypatch.setattr(ui, "to_instrument_key", lambda t: "NSE_EQ|X")
    monkeypatch.setattr("trading.history_store.download_ticker_history", lambda b, k, years, today, **kw: raw)
    assert scheduler._refetch_history("BLSE.NS", "test", broker=object(), today=date(2026, 12, 15))
    got = records_to_df(saved[-1])
    assert np.allclose(got["Close"].to_numpy(), clean["Close"].to_numpy(), rtol=1e-4)
    assert saved[-1]["basis"]["keys"][KEY]["state"] == "restated"
    acts = [e["action"] for e in p.decision_journal]
    assert "HISTORY_BASIS_STORED" in acts and "HISTORY_REFETCHED" in acts


def test_the_record_rides_the_mongo_mirror_both_ways(clean_basis, monkeypatch):
    from trading.paper import Portfolio
    p, pos = clean_basis
    monkeypatch.setattr(db, "closed_history_policy", lambda: {})
    p.history_basis = {"copies": {KEY: {"ex_date": T, "closes": {"2026-12-11": [320.0, "raw"]}}},
                       "state": {KEY: {"state": "undecided", "ticker": "BLSE.NS"}}}
    docs = []
    monkeypatch.setattr(db, "save_portfolio", lambda doc: docs.append(doc))
    p.save()
    back = Portfolio.fresh(state.cfg())
    state._hydrate_portfolio_from_mongo(back, docs[-1])
    assert back.history_basis == p.history_basis


# ------------------------------------------------------- Positions page ---
def test_the_positions_row_says_what_was_done(clean_basis):
    from web.tests.test_trade_audit_2026_10_21 import _owner
    p, pos = clean_basis
    p.positions = {pos.ticker: pos}
    p.history_basis = {"state": {KEY: {"ticker": pos.ticker, "state": "restated", "ex_date": T,
                                       "ratio": 2.0, "bars": 245, "since": "2026-12-15T04:30:00"}}}
    page = _owner().get("/positions").text
    assert 'data-history-basis="restated"' in page and "245 day(s) before the ex 2026-12-14" in page
    # read side only: the stored chart still shows the step (review of 15 Dec)
    assert 'data-history-stored="no"' in page and "the stored chart is corrected once" in page
    p.history_basis["state"][KEY]["stored"] = True
    page = _owner().get("/positions").text
    assert 'data-history-stored="yes"' in page and "the stored chart is corrected once" not in page
    p.history_basis["state"][KEY].update(carried=False)
    page = _owner().get("/positions").text
    assert "put back on the old share price (× 2.0)" in page and "it was not carried out" in page
    p.history_basis = {"state": {KEY: {"ticker": pos.ticker, "state": "undecided", "ex_date": T,
                                       "ratio": 1.1, "reason": "ratio_too_small",
                                       "paused": ["score", "danger"], "since": "2026-12-15T04:30:00"}}}
    page = _owner().get("/positions").text
    assert 'data-history-basis="undecided"' in page
    assert "the score check, the score-tightened trail and the danger alarms are paused" in page
    assert "the ratio is too small" in page
    # a score-only pause is named as one (review of 15 Dec)
    p.history_basis["state"][KEY]["paused"] = ["score"]
    page = _owner().get("/positions").text
    assert "the score check and the score-tightened trail are paused for this stock (the danger alarms run)" in page


def test_a_paused_score_never_shows_an_older_number(clean_basis):
    from web.tests.test_trade_audit_2026_10_21 import _owner
    p, pos = clean_basis
    p.positions = {pos.ticker: pos}
    older = {"ts": "2026-12-14T05:00:00", "action": "HOLD", "ticker": pos.ticker, "current_score": 41.0}
    p.decision_journal = [older]
    assert 'data-marker="decay"' in _owner().get("/positions").text       # 41 is near the floor
    p.decision_journal = [older, {"ts": "2026-12-15T05:00:00", "action": "HOLD", "ticker": pos.ticker,
                                  "current_score": None, "score_paused": "history_basis"}]
    assert 'data-marker="decay"' not in _owner().get("/positions").text


def test_a_store_line_is_journaled_only_when_the_write_landed(clean_basis):
    p, pos = clean_basis
    p.decision_journal = []
    lines = [{"action": "PRE_EX_HISTORY_COPIED", "ticker": "BLSE.NS"},
             {"action": "HISTORY_BASIS_STORED", "ticker": "BLSE.NS"}]
    scheduler._journal_basis_lines(p, list(lines), landed=False)
    assert [x["action"] for x in p.decision_journal] == ["PRE_EX_HISTORY_COPIED"]
    p.decision_journal = []
    scheduler._journal_basis_lines(p, list(lines), landed=True)
    assert [x["action"] for x in p.decision_journal] == ["PRE_EX_HISTORY_COPIED", "HISTORY_BASIS_STORED"]


# ------------------------------------------------ review of 15 Dec (store) ---
def test_no_copy_is_taken_once_the_holding_has_absorbed_the_action(clean_basis, monkeypatch):
    """store-1: after the apply, the stored doc and the marks are no longer
    pre-ex evidence, so neither the 08:50 job nor the ex-date top-up copies."""
    p, pos = clean_basis
    _applied(p, pos)
    p.history_basis = {}
    raw = _raw(_clean(end="2026-12-11"))
    row = {"symbol": "BLSE", "exDate": "14-Dec-2026", "subject": "Bonus 1:1", "series": "EQ"}
    tca.set_store_reader(lambda syms: [row] if "BLSE" in syms else [])
    monkeypatch.setattr(db, "history_docs", lambda names, rows=0: {"BLSE.NS": df_to_records("BLSE.NS", raw)})
    monkeypatch.setattr(scheduler, "_ist_today_iso", lambda: "2026-12-11")
    assert scheduler._preex_copy_step(p, "08:50") == []
    store = {"BLSE.NS": df_to_records("BLSE.NS", raw)}
    top_up_history(_Broker(_clean(end=T)), {"BLSE.NS": "K"}, load_doc=store.get,
                   save_doc=lambda d: store.__setitem__(d["_id"], d), today=date(2026, 12, 14),
                   fresh_within_days=0,
                   normalize=scheduler._history_basis_normalizer("daily_topup", [], today_iso=T))
    assert not (p.history_basis.get("copies") or {})


def test_the_copy_starts_after_an_earlier_action(clean_basis, monkeypatch):
    """Two actions close together: the second one's copy holds only days after
    the first one's ex-date (days before it are on yet another basis)."""
    p, pos = clean_basis
    p.positions = {pos.ticker: pos}
    pos.ca_applied, pos.ca_pending = [], {}
    p.history_basis = {}
    raw = _raw(_clean(end="2026-12-10"))
    rows = [{"symbol": "BLSE", "exDate": "01-Dec-2026", "subject": "Face Value Split From Rs 10 To Rs 5", "series": "EQ"},
            {"symbol": "BLSE", "exDate": "14-Dec-2026", "subject": "Bonus 1:1", "series": "EQ"}]
    tca.set_store_reader(lambda syms: rows if "BLSE" in syms else [])
    monkeypatch.setattr(db, "history_docs", lambda names, rows=0: {"BLSE.NS": df_to_records("BLSE.NS", raw)})
    monkeypatch.setattr(scheduler, "_ist_today_iso", lambda: "2026-12-11")
    scheduler._preex_copy_step(p, "08:50")
    cp = p.history_basis["copies"][KEY]
    assert cp["first"] >= "2026-12-01" and min(cp["closes"]) >= "2026-12-01"


def test_a_refused_write_leaves_no_store_line_and_no_stored_state(clean_basis, monkeypatch):
    """store-5: the top-up saves per doc; a doc Mongo refused journals no
    HISTORY_BASIS_STORED and records nothing as stored."""
    p, pos = clean_basis
    clean = _clean()
    raw = _raw(clean)
    _applied(p, pos)
    _copy_into(p, raw)
    p.decision_journal = []
    store = {"BLSE.NS": df_to_records("BLSE.NS", raw[raw.index < pd.Timestamp(T)])}
    monkeypatch.setattr(db, "save_history_doc", lambda doc: False)
    landed, lines = set(), []
    top_up_history(_Broker(raw), {"BLSE.NS": "K"}, load_doc=store.get,
                   save_doc=scheduler._landing_save(landed), today=date(2026, 12, 15),
                   fresh_within_days=0, normalize=scheduler._history_basis_normalizer("test", lines))
    assert landed == set() and any(x["action"] == "HISTORY_BASIS_STORED" for x in lines)
    scheduler._journal_basis_lines(p, lines, landed)
    assert not [x for x in p.decision_journal if x["action"] == "HISTORY_BASIS_STORED"]
    assert not (p.history_basis.get("state") or {}).get(KEY, {}).get("stored")


def test_a_refused_refetch_is_reported_as_failed(clean_basis, monkeypatch):
    p, pos = clean_basis
    clean = _clean()
    raw = _raw(clean)
    _applied(p, pos)
    _copy_into(p, raw)
    p.decision_journal = []
    monkeypatch.setattr(db, "save_history_doc", lambda doc: False)
    monkeypatch.setattr(db, "load_history_doc", lambda t, strict=False: None)
    monkeypatch.setattr(db, "is_connected", lambda: True)
    import trading.brokers.upstox_instruments as ui
    monkeypatch.setattr(ui, "to_instrument_key", lambda t: "NSE_EQ|X")
    monkeypatch.setattr("trading.history_store.download_ticker_history", lambda b, k, years, today, **kw: raw)
    assert not scheduler._refetch_history("BLSE.NS", "test", broker=object(), today=date(2026, 12, 15))
    acts = [e["action"] for e in p.decision_journal]
    assert "HISTORY_REFETCH_FAILED" in acts
    assert "HISTORY_BASIS_STORED" not in acts and "HISTORY_REFETCHED" not in acts


def test_a_landed_write_is_recorded_so_positions_can_say_the_chart_is_corrected(clean_basis):
    """store-7: a held stock's landed restatement is kept on the book as
    stored; an undecided record from the exit pass is never overwritten."""
    p, pos = clean_basis
    p.positions = {pos.ticker: pos}
    p.decision_journal = []
    line = {"ts": "2026-12-15T03:00:00", "action": "HISTORY_BASIS_STORED", "ticker": pos.ticker,
            "actions": [{"key": KEY, "state": "restated", "restated": 245, "ratio": 2.0, "ex_date": T,
                         "carried": True, "first": "2025-12-01", "last": "2026-12-11"}]}
    p.history_basis = {}
    scheduler._journal_basis_lines(p, [dict(line)], {pos.ticker})
    st = p.history_basis["state"][KEY]
    assert st["state"] == "restated" and st["stored"] is True and st["bars"] == 245
    p.history_basis = {"state": {KEY: {"state": "undecided", "ticker": pos.ticker, "paused": ["score"]}}}
    scheduler._journal_basis_lines(p, [dict(line)], {pos.ticker})
    assert p.history_basis["state"][KEY]["state"] == "undecided"


def test_an_earlier_row_not_carried_out_does_not_cut_the_copy(clean_basis, monkeypatch):
    """Round 2: the earlier row expired (not carried out), so the later
    action's copy keeps the days before it."""
    p, pos = clean_basis
    p.positions = {pos.ticker: pos}
    pos.ca_applied = []
    pos.ca_pending = {"BLSE|2026-12-01": {"state": "expired", "ratio": 2.0, "ex_date": "2026-12-01"}}
    p.history_basis = {}
    raw = _raw(_clean(end="2026-12-10"))
    rows = [{"symbol": "BLSE", "exDate": "01-Dec-2026", "subject": "Face Value Split From Rs 10 To Rs 5", "series": "EQ"},
            {"symbol": "BLSE", "exDate": "14-Dec-2026", "subject": "Bonus 1:1", "series": "EQ"}]
    tca.set_store_reader(lambda syms: rows if "BLSE" in syms else [])
    monkeypatch.setattr(db, "history_docs", lambda names, rows=0: {"BLSE.NS": df_to_records("BLSE.NS", raw)})
    monkeypatch.setattr(scheduler, "_ist_today_iso", lambda: "2026-12-11")
    scheduler._preex_copy_step(p, "08:50")
    cp = p.history_basis["copies"][KEY]
    assert cp["first"] < "2026-12-01" and len(cp["closes"]) == len(raw)


def test_a_doc_that_cannot_be_read_or_checked_is_never_replaced_unstamped(clean_basis, monkeypatch):
    """Round 2 (store S4): a read error during the re-fetch fails the re-fetch
    instead of writing a doc with no stamp; a top-up counts it failed; a
    stamped doc whose check raises is skipped."""
    p, pos = clean_basis
    clean = _clean()
    raw = _raw(clean)
    _applied(p, pos)
    p.decision_journal = []
    saved = []
    monkeypatch.setattr(db, "save_history_doc", lambda doc: saved.append(doc))
    monkeypatch.setattr(db, "is_connected", lambda: True)

    def boom(t, strict=False):
        if strict:
            raise RuntimeError("read timed out")
        return None
    monkeypatch.setattr(db, "load_history_doc", boom)
    import trading.brokers.upstox_instruments as ui
    monkeypatch.setattr(ui, "to_instrument_key", lambda t: "NSE_EQ|X")
    monkeypatch.setattr("trading.history_store.download_ticker_history", lambda b, k, years, today, **kw: raw)
    assert not scheduler._refetch_history("BLSE.NS", "test", broker=object(), today=date(2026, 12, 15))
    assert saved == [] and "HISTORY_REFETCH_FAILED" in [e["action"] for e in p.decision_journal]
    # a top-up: the read fails -> that name fails, nothing saved
    summ = top_up_history(_Broker(raw), {"BLSE.NS": "K"}, load_doc=lambda t: boom(t, strict=True),
                          save_doc=saved.append, today=date(2026, 12, 15), fresh_within_days=0)
    assert summ["failed"] == 1 and saved == []
    # a stamped doc whose check raises is skipped, never saved unchecked
    stamp = {"keys": {KEY: {"ratio": 2.0, "ex_date": T, "boundary": T, "state": "restated",
                            "from": hb._days(clean)[0]}}}
    store = {"BLSE.NS": df_to_records("BLSE.NS", clean.iloc[:-1], basis=stamp)}

    def bad(*a):
        raise ValueError("bug")
    monkeypatch.setattr("trading.history_store.download_ticker_history",
                        lambda b, k, years=1, today=None, **kw: raw)
    reached = []

    def bad_after(*a):
        reached.append(1)
        bad()
    summ = top_up_history(_Broker(raw), {"BLSE.NS": "K"}, load_doc=store.get, save_doc=saved.append,
                          today=date(2026, 12, 15), fresh_within_days=0, normalize=bad_after)
    assert reached == [1]                           # the check really ran and raised
    assert summ["failed"] == 1 and saved == []
    # an unstamped doc whose check raises still saves as before
    plain = {"BLSE.NS": df_to_records("BLSE.NS", clean.iloc[:-1])}
    summ = top_up_history(_Broker(raw), {"BLSE.NS": "K"}, load_doc=plain.get, save_doc=saved.append,
                          today=date(2026, 12, 15), fresh_within_days=0, normalize=bad_after)
    assert summ["ok"] == 1 and len(saved) == 1


def test_the_store_line_says_put_back_for_an_action_not_carried_out():
    line = scheduler._stored_why("BLSE.NS", [{"restated": 259, "carried": False}], {"divided": 0, "kept": 0})
    assert "put back on the old share price" in line and "divided by the company" not in line
    line = scheduler._stored_why("BLSE.NS", [{"restated": 10, "carried": True}], {"divided": 3, "kept": 0})
    assert "10 day(s) still on the old share price were divided" in line and "3 day(s) of the new download" in line
