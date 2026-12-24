"""Row S55: the closed trades with their segment and stored buy record, as one download.

Owner, 24 Dec 2026: "For that you give file to download the closed trades, full 100% formula and
other requirements and will run in colab". The plain Trades download names no segment and none of
a buy's own readings; this one does, and stays a read: nothing stored changes.
"""
import contextlib
import copy
import json
import math
import threading
from datetime import datetime

import pytest

from trading import decision_evidence as de
from trading.config import Config
from trading.engine import TradingEngine
from trading.paper import ClosedTrade, Portfolio
from web import db, state, trades_full

BOUGHT, SOLD = datetime(2026, 12, 1, 3, 52), datetime(2026, 12, 9, 9, 30)


@pytest.fixture
def sold(tmp_path, monkeypatch):
    """One trade bought, changed and sold by the engine itself: its record is the real shape."""
    from trading.orders import apply_custom_levels
    cfg = Config(state_dir=str(tmp_path), mode="swing")
    cfg.apply_mode_preset()
    e = TradingEngine(cfg, Portfolio.fresh(cfg))
    monkeypatch.setattr(e, "_target_for", lambda *a, **k: 120.)
    monkeypatch.setattr(e, "_stop_for", lambda *a, **k: 95.)
    e._open({"ticker": "AAA.NS", "score": 80., "components": {"momentum_1m": 80., "catalyst": 50.},
             "timing_pass": True, "reasoning": "Score 80.0/100"}, 10, 100., BOUGHT)
    apply_custom_levels(e.portfolio.positions["AAA.NS"], 8., 25.)         # the owner's own stop and target
    e._close("AAA.NS", 105., "OWNER_SELL", SOLD)
    return e.portfolio, cfg, e.portfolio.trades[-1]


def _check(state, value=None, threshold=None, role="gate", reason=""):
    return {"state": state, "value": value, "threshold": threshold, "reason": reason, "role": role}


def _trade(ticker="AAA.NS", mode="swing", evidence=None, **kw):
    base = dict(ticker=ticker, qty=1500, entry_date=BOUGHT, exit_date=SOLD, entry_price=100.05, exit_price=94.85,
                gross_pnl=-7800.0, costs=410.0, net_pnl=-8210.0, reason="STOP_LOSS", sector="Metal", entry_score=71.4,
                reasoning="Score 71.4/100. Top drivers: momentum_1m=80", tags=[], mode=mode, trade_evidence=evidence or {})
    return ClosedTrade(**{**base, **kw})


def _moved(n=1):
    """What the book keeps of a record it moved to the database."""
    return {"schema": 1, "trade_id": f"t{n}", "archived": True, "entry_id": f"b{n}", "exit_id": f"s{n}"}


def _book(tmp_path, *trades):
    cfg = Config()
    cfg.state_dir = str(tmp_path)
    book = Portfolio(cfg)
    book.trades = list(trades)
    return book, cfg


# ------------------------------------------------------------------ one row
def test_a_real_record_keeps_its_readings_and_loses_its_heavy_copies(sold):
    _, _, trade = sold
    stored = copy.deepcopy(trade.trade_evidence)
    row = trades_full.row(trade)
    text = json.dumps(row, allow_nan=False)
    assert len(json.dumps(stored, default=str)) > 2 * len(text) and len(text) < 12000
    for gone in ("validation", "validation_run", "data_zlib_base64", "market_context", "buy_costs", "charge_evidence"):
        assert f'"{gone}"' not in text
    assert row["record"] == "stored" and row["segment"] == "swing"
    assert row["buy"]["fill"]["stop"] == 95.0 and row["buy"]["fill"]["target"] == 120.0 and row["buy"]["fill"]["qty"] == 10
    assert row["buy"]["id"] == stored["entry"]["id"] and "sizing" in row["buy"] and "quote" in row["buy"] and "bar" in row["buy"]
    assert row["sale"]["trigger"] == "OWNER_SELL" and row["sale"]["fill"]["qty"] == 10
    assert row["sale"]["accounting"]["net_pnl"] == stored["exit"]["accounting"]["net_pnl"]
    # the owner's own change of stop and target is kept with what stood before and after
    assert len(row["changes"]) == 1 and row["changes"][0]["before"]["stop"] == 95.0
    assert row["changes"][0]["after"]["stop"] == pytest.approx(92.0) and row["changes"][0]["after"]["target"] == pytest.approx(125.0)
    assert row["stop_moves"][0]["before"]["stop"] == 95.0 and row["stop_moves"][0]["after"]["stop"] == pytest.approx(92.0)
    assert row["stop_moves_since"] == stored["stop_moves_since"] and row["changes_left_out"] == 0
    assert trade.trade_evidence == stored                                  # reading it changed nothing


def test_a_check_keeps_its_value_and_says_when_it_was_no_refusal():
    reason = "No depth for this stock " + "x" * 400
    gates = {"score": _check("passed", 71.4, 60.0), "spread": _check("unavailable", None, 0.1, reason=reason),
             "candle": _check("skipped", role="advisory"), "ocean_danger": _check("failed", ["T12W_0079"], [], role="exit_trigger"),
             "turnover": _check("failed", 3.1, 5.0, reason="below the floor")}
    got = trades_full.slim({"gates": gates, "reason": "y" * 650, "note": "z" * 650, "sizing": {"sigma": float("nan"), "n": 3}})
    assert got["gates"]["score"] == {"state": "passed", "value": 71.4, "threshold": 60.0}
    assert got["gates"]["spread"]["state"] == "unavailable" and len(got["gates"]["spread"]["reason"]) == 200
    assert "candle" not in got["gates"]                                   # never reached: absent
    assert got["gates"]["ocean_danger"] == {"state": "failed", "value": ["T12W_0079"], "threshold": [], "role": "exit_trigger"}
    assert got["gates"]["turnover"] == {"state": "failed", "value": 3.1, "threshold": 5.0, "reason": "below the floor"}
    assert got["reason"] == "y" * 600 and got["note"] is None             # a reason is cut, a long copy is dropped
    assert got["sizing"] == {"sigma": None, "n": 3}
    # the parts of the score a scan stores with its buy pass through as they are
    assert trades_full.slim({"components": {"momentum_1m": 80.0, "catalyst": 50.0}})["components"] == {"momentum_1m": 80.0, "catalyst": 50.0}


def test_a_long_list_keeps_its_newest_entries():
    assert trades_full.slim(list(range(100))) == list(range(36, 100))
    moves = [{"at": f"2026-12-{d:02d}", "reason": "r", "before": {}, "after": {}} for d in range(1, 31)] * 3
    row = trades_full.row(_trade(evidence={"entry": {"id": "b"}, "amendments": moves, "amendments_omitted": 7, "stop_moves_omitted": 2}))
    assert len(row["changes"]) == 64 and row["changes"][-1]["at"] == "2026-12-30" and row["changes"][0]["at"] == "2026-12-27"
    assert row["changes_left_out"] == 7 and row["stop_moves_left_out"] == 2
    # what decided a change (an alarm's reading) travels with it; an empty one adds nothing
    alarm = {"at": "2026-12-02", "reason": "danger_tighten", "before": {"stop": 95.0}, "after": {"stop": 97.5},
             "details": {"fired": ["T12W_0079"], "leash_pct": 2.5}}
    quiet = {"at": "2026-12-03", "reason": "split", "before": {"qty": 1}, "after": {"qty": 2}, "details": {}}
    got = trades_full.row(_trade(evidence={"entry": {"id": "b"}, "amendments": [alarm, quiet]}))["changes"]
    assert got == [alarm, {k: v for k, v in quiet.items() if k != "details"}]


@pytest.mark.parametrize("kw, want", [
    (dict(mode="positional"), "positional"),
    (dict(mode="", reasoning="MOM 70 + QUALITY 60 (blend 35%) = 66"), "nifty200_momentum"),
    (dict(mode="swing", tags=["ocean"]), "ocean"),
    (dict(mode="", reasoning="Score 71.0/100"), "other"),             # not on record: said, not guessed
])
def test_each_trade_names_its_segment_as_the_app_itself_reads_it(kw, want):
    assert trades_full.row(_trade(**kw))["segment"] == want


def test_an_old_trade_with_no_stored_record_says_so():
    row = trades_full.row(_trade(entry_notes="a note"))
    assert row["record"] == "none" and row["buy"] == {} and row["sale"] == {} and row["stop_moves"] == [] and row["changes"] == []
    assert row["entry_date"] == "2026-12-01T03:52:00" and row["net_pnl"] == -8210.0 and row["entry_notes"] == "a note"


def test_a_record_the_book_moved_to_the_database_is_read_back_or_said_missing(sold):
    _, _, real = sold
    full = copy.deepcopy(real.trade_evidence)
    found = trades_full.row(_trade(evidence=_moved(1)), {"s1": full})
    assert found["record"] == "stored" and found["buy"]["fill"]["stop"] == 95.0 and found["sale"]["trigger"] == "OWNER_SELL"
    lost = trades_full.row(_trade(evidence=_moved(2)), {"s1": full})
    assert lost["record"] == "not found" and lost["buy"] == {} and lost["sale"] == {}


def test_a_holding_from_before_records_were_kept_says_it_has_a_sale_record_only(sold):
    """Bought before 12 Nov 2026, sold after: the app stores a placeholder for the buy. It is not
    a buy record, and a review must not count it as one."""
    _, _, real = sold
    ev = copy.deepcopy(real.trade_evidence)
    ev["entry"] = {"status": "unavailable", "reason": "Entry predates recorded decision evidence"}
    row = trades_full.row(_trade(evidence=ev))
    assert row["record"] == "sale only" and row["buy"] == {} and row["sale"]["trigger"] == "OWNER_SELL"


def test_a_record_moved_to_the_database_while_the_file_is_made_is_not_lost(sold):
    """A save can replace a trade's record by its mark between the moment the file is begun and the
    moment that trade is written. The file uses the record as it stood at the beginning."""
    _, _, real = sold
    t = _trade(evidence=copy.deepcopy(real.trade_evidence))
    stood = t.trade_evidence
    t.trade_evidence = _moved(7)                                         # the save, meanwhile
    assert trades_full.row(t, {}, stood)["record"] == "stored"
    assert trades_full.row(t, {})["record"] == "not found"               # read afresh it would have asked for an id nobody fetched


# ------------------------------------------------------------------ settings
def test_the_settings_are_rules_only_and_each_segment_has_its_own_numbers():
    from web.routes.settings_routes import PRESET_OWNED_FIELDS
    cfg = Config()
    cfg.mode = "short"                                                   # the app stands on any segment when the file is made
    cfg.preset_overrides = {"swing": {"min_score_to_enter": 64.0}}
    cfg.apply_mode_preset()
    before = dataclasses_dict(cfg)
    got, seg = trades_full.settings(cfg), trades_full.segments(cfg)
    assert got["min_position_value"] == cfg.min_position_value and got["quality_blend_pct"] == cfg.quality_blend_pct
    assert got["preset_overrides"] == {"swing": {"min_score_to_enter": 64.0}}
    assert got["candle_confirm_skip_modes"] == list(cfg.candle_confirm_skip_modes)
    for name in ("state_dir", "universe", "custom_universe", "sector_map", "mode", *PRESET_OWNED_FIELDS):
        assert name not in got                                              # a segment's own numbers are not the book's
    assert not [k for k in got if any(w in k.lower() for w in trades_full.SECRET)]
    assert set(seg) == {"nifty200_momentum", "intraday", "short", "swing", "positional"}
    assert seg["nifty200_momentum"]["min_score_to_enter"] == 62.0 and seg["intraday"]["min_score_to_enter"] == 72.0
    assert seg["swing"]["min_score_to_enter"] == 64.0                      # the owner's stored change, not the preset's 60
    assert seg["swing"]["max_hold_days"] == 20 and seg["positional"]["max_hold_days"] == 252
    assert all(set(v) == set(PRESET_OWNED_FIELDS) for v in seg.values())
    assert dataclasses_dict(cfg) == before and cfg.mode == "short" and cfg.max_hold_days == 63      # the shared settings were not touched
    json.dumps([got, seg], allow_nan=False)


def dataclasses_dict(cfg):
    import dataclasses
    return {f.name: copy.deepcopy(getattr(cfg, f.name)) for f in dataclasses.fields(cfg)}


def test_a_setting_that_could_be_a_key_never_leaves(monkeypatch):
    import dataclasses

    @dataclasses.dataclass
    class Cfg:
        min_position_value: float = 150000.0
        upstox_api_key: str = "abc"
        push_topic: str = "t"
        owner_email: str = "e"
        odd: float = float("inf")
        universe: tuple = ("A.NS",)
        watch: tuple = tuple(f"X{i:04d}.NS" for i in range(600))         # a stock list under another name: too long to be a rule
        short_list: tuple = ("a", "b")
    assert trades_full.settings(Cfg()) == {"min_position_value": 150000.0, "short_list": ["a", "b"]}


# ------------------------------------------------------------------ the file
def test_the_file_is_one_trade_a_line_archive_first_and_counts_what_it_holds(tmp_path, sold):
    _, _, real = sold
    broken = _trade("BAD.NS")
    broken.exit_date = None                                              # a row of the book that cannot be written
    book, cfg = _book(tmp_path, real, _trade("CCC.NS"), _trade("MOV.NS", evidence=_moved(1)), _trade("GONE.NS", evidence=_moved(2)), broken)
    asked = []

    def read_moved(ids):
        asked.append(list(ids))
        return {"s1": copy.deepcopy(real.trade_evidence)}
    twice = _trade("CCC.NS").to_dict()                                   # archived and not yet trimmed from the book: written once
    path = trades_full.write(book, cfg, read_archive=lambda: [_trade("OLD.NS").to_dict(), {"ticker": "BROKEN"}, twice], read_moved=read_moved)
    doc = json.load(open(path))
    assert asked == [["s1", "s2"]]                                        # one read for the moved records of these trades
    assert [(t["ticker"], t["record"]) for t in doc["closed_trades"]] == [
        ("OLD.NS", "none"), ("AAA.NS", "stored"), ("CCC.NS", "none"), ("MOV.NS", "stored"), ("GONE.NS", "not found")]
    assert (doc["trades"], doc["with_record"], doc["with_sale_record_only"], doc["without_record"], doc["record_not_found"],
            doc["rows_left_out_unreadable"]) == (5, 2, 0, 2, 1, 2)
    assert "15 Sep 2026" in doc["left_out_on_purpose"]
    assert doc["schema"] == trades_full.SCHEMA and doc["times"].startswith("UTC") and doc["segment_on"] == cfg.mode
    assert doc["segments"]["swing"]["max_hold_days"] == 20 and doc["settings"]["min_position_value"] == cfg.min_position_value
    assert sum(1 for _ in open(path)) - 1 == 5                           # one trade a line
    assert _made(book) == [trades_full.NAME + ".json"]                   # and no half-made file beside it


def _made(book):
    import os

    from trading.reports import _ensure_dir
    return sorted(os.listdir(_ensure_dir(book)))


@pytest.mark.parametrize("what", ["archive", "records", "later records"])
def test_a_database_that_does_not_answer_leaves_no_file(tmp_path, monkeypatch, what):
    monkeypatch.setattr(trades_full, "CHUNK", 2)
    book, cfg = _book(tmp_path, *[_trade(f"M{i}.NS", evidence=_moved(i)) for i in range(5)])
    calls = []

    def refuse(*a):
        raise RuntimeError("database refused")

    def later(ids):
        calls.append(ids)
        if len(calls) == 3:                                              # the file is half written by now
            refuse()
        return {}
    with pytest.raises(RuntimeError):
        trades_full.write(book, cfg, read_archive=refuse if what == "archive" else None,
                          read_moved=refuse if what == "records" else later)
    assert _made(book) == []


def test_a_save_that_moves_a_record_while_the_file_is_written_does_not_lose_it(tmp_path, monkeypatch, sold):
    """The file takes each record as it stood when it was begun. Here the 'save' happens during the
    first database read: the second trade's record is swapped for its mark before its row is written."""
    _, _, real = sold
    monkeypatch.setattr(trades_full, "CHUNK", 1)
    late = _trade("LATE.NS", evidence=copy.deepcopy(real.trade_evidence))
    book, cfg = _book(tmp_path, _trade("MOV.NS", evidence=_moved(1)), late)

    def read_moved(ids):
        late.trade_evidence = _moved(9)                                  # the save, meanwhile
        return {i: copy.deepcopy(real.trade_evidence) for i in ids if i == "s1"}
    doc = json.load(open(trades_full.write(book, cfg, read_moved=read_moved)))
    assert [(t["ticker"], t["record"]) for t in doc["closed_trades"]] == [("MOV.NS", "stored"), ("LATE.NS", "stored")]
    assert doc["record_not_found"] == 0


def test_the_moved_records_are_read_a_few_at_a_time_and_the_file_is_the_same(tmp_path, monkeypatch, sold):
    """A book of thousands must not be decoded into memory at once: records are read and written
    a hundred trades at a time (two here)."""
    _, _, real = sold
    stored = {f"s{i}": copy.deepcopy(real.trade_evidence) for i in range(7)}
    book, cfg = _book(tmp_path, *[_trade(f"M{i}.NS", evidence=_moved(i)) if i % 3 else _trade(f"M{i}.NS") for i in range(7)])
    asked = []

    def read_moved(ids):
        asked.append(list(ids))
        return {i: stored[i] for i in ids}
    whole = json.load(open(trades_full.write(book, cfg, read_moved=read_moved)))["closed_trades"]
    assert asked == [["s1", "s2", "s4", "s5"]]
    monkeypatch.setattr(trades_full, "CHUNK", 2)
    asked.clear()
    doc = json.load(open(trades_full.write(book, cfg, read_moved=read_moved)))
    assert asked == [["s1"], ["s2"], ["s4", "s5"]]                        # trades 0-1, 2-3, 4-5; the last pair has no moved record
    assert doc["closed_trades"] == whole and doc["trades"] == 7 and doc["with_record"] == 4 and doc["without_record"] == 3


def test_a_file_that_cannot_be_finished_leaves_nothing_behind(tmp_path, monkeypatch):
    import os
    book, cfg = _book(tmp_path, _trade("AAA.NS"))

    def refuse(*a):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(OSError):
        trades_full.write(book, cfg)
    assert _made(book) == []


def test_no_moved_record_means_no_question_to_the_database(tmp_path, sold):
    _, _, real = sold
    book, cfg = _book(tmp_path, real, _trade("CCC.NS"))
    doc = json.load(open(trades_full.write(book, cfg, read_moved=lambda ids: pytest.fail("asked for nothing"))))
    assert doc["with_record"] == 1 and doc["without_record"] == 1


def test_an_empty_book_gives_a_whole_file(tmp_path):
    book, cfg = _book(tmp_path)
    path = trades_full.write(book, cfg)
    assert json.load(open(path))["closed_trades"] == [] and sum(1 for _ in open(path)) - 1 == 0


def test_a_number_that_is_not_a_number_never_breaks_the_file(tmp_path):
    book, cfg = _book(tmp_path, _trade(entry_score=float("nan"), costs=math.inf))
    doc = json.load(open(trades_full.write(book, cfg)))
    assert doc["closed_trades"][0]["entry_score"] is None and doc["closed_trades"][0]["costs"] is None


def test_two_downloads_at_once_each_get_a_whole_file(tmp_path, sold):
    _, _, real = sold
    book, cfg = _book(tmp_path, *[_trade(f"S{i:03d}.NS", evidence=copy.deepcopy(real.trade_evidence)) for i in range(150)])
    errors = []

    def one():
        try:
            assert len(json.load(open(trades_full.write(book, cfg)))["closed_trades"]) == 150
        except Exception as e:                                           # noqa: BLE001
            errors.append(e)
    threads = [threading.Thread(target=one) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and _made(book) == [trades_full.NAME + ".json"]


# ------------------------------------------------------------------ the database reads
_BOUNDS = []                # every time bound opened, by its label
_INSIDE = []                # set while a time bound is open: a cursor read outside it would hang on a dead connection


class _Rows:
    def __init__(self, docs, fail=False):
        self.docs, self.fail, self.asked = docs, fail, []

    def find(self, query, projection=None):
        if self.fail:
            raise RuntimeError("refused")
        self.asked.append((query, projection))
        keep = lambda d: ("_id" not in query or d["_id"] in query["_id"]["$in"]) and not (                 # noqa: E731
            query.get("pre_mars") == {"$ne": True} and d.get("pre_mars"))
        return _Cursor([copy.deepcopy(d) for d in self.docs if keep(d)], bounded=bool(_INSIDE))

    def count_documents(self, query, **kw):
        return len(self.find(query).rows)


class _Cursor:
    def __init__(self, rows, bounded):
        self.rows, self.must_be_bounded = rows, bounded

    def sort(self, key, way):
        self.rows.sort(key=lambda d: d[key], reverse=way < 0)
        return self

    def limit(self, n):
        self.rows = self.rows[:n]
        return self

    def __iter__(self):
        assert bool(_INSIDE) == self.must_be_bounded, "the rows were read outside the time bound they were asked under"
        return iter(self.rows)


@contextlib.contextmanager
def _bound(label=""):
    _INSIDE.append(label)
    _BOUNDS.append(label)
    try:
        yield
    finally:
        _INSIDE.pop()


class _Db:
    def __init__(self, records=(), trades=(), fail=False):
        self.trade_evidence, self.trades = _Rows(list(records), fail), _Rows(list(trades), fail)


def test_the_moved_records_are_read_in_one_strict_read_without_the_heavy_copies(monkeypatch):
    fake = _Db(records=[{"_id": "s1", "trade_id": "t1", "entry": {"id": "b1"}}, {"_id": "s9", "trade_id": "t9"}])
    monkeypatch.setattr(db, "_CONNECTED", True)
    monkeypatch.setattr(db, "_DB", fake)
    bound = []

    @contextlib.contextmanager
    def bounded(label=""):
        bound.append(label)
        with _bound(label):
            yield
    monkeypatch.setattr(db, "bounded", bounded)
    assert db.read_trade_records(["s1", "s1", "", None, "s2"]) == {"s1": {"trade_id": "t1", "entry": {"id": "b1"}}}
    assert bound == ["trade records for the download"]                    # a database that hangs cannot hold the download for ever
    assert fake.trade_evidence.asked == [({"_id": {"$in": ["s1", "s2"]}}, {"validation": 0, "exit.validation_run": 0})]
    assert db.read_trade_records([]) == {} and len(fake.trade_evidence.asked) == 1      # nothing to ask: no read
    monkeypatch.setattr(db, "_DB", _Db(fail=True))
    with pytest.raises(RuntimeError):
        db.read_trade_records(["s1"])
    monkeypatch.setattr(db, "_CONNECTED", False)
    with pytest.raises(RuntimeError):
        db.read_trade_records(["s1"])


def test_the_archive_read_can_be_asked_to_fail_loudly_and_is_quiet_as_before_when_not(monkeypatch):
    monkeypatch.setattr(db, "_CONNECTED", True)
    monkeypatch.setattr(db, "bounded", _bound)
    rows = [{"ticker": "NEW.NS", "exit_date": "2026-11-01"}, {"ticker": "OLD.NS", "exit_date": "2026-10-01"},
            {"ticker": "BEFORE.NS", "exit_date": "2026-09-01", "pre_mars": True}]
    fake = _Db(trades=rows)
    monkeypatch.setattr(db, "_DB", fake)
    _BOUNDS.clear()
    assert [t["ticker"] for t in db.list_trades()] == ["OLD.NS", "NEW.NS"] and _BOUNDS == []          # the plain download: as it was
    assert [t["ticker"] for t in db.list_trades(strict=True)] == ["OLD.NS", "NEW.NS"]                 # oldest first
    assert _BOUNDS == ["closed-trade archive for the download"]           # a database that hangs cannot hold the download for ever
    # the strict read leaves the two heavy copies in the database and is bounded in time; the plain one is as it was
    assert [a[1] for a in fake.trades.asked] == [{"_id": 0}, {"_id": 0, "trade_evidence.validation": 0, "trade_evidence.exit.validation_run": 0}]
    assert db.count_archived_trades() == 3 and db.count_archived_trades(listed=True) == 2      # the page counts what the file holds
    monkeypatch.setattr(db, "_DB", _Db(fail=True))
    assert db.list_trades() == []                                         # the plain Trades download, unchanged
    with pytest.raises(RuntimeError):
        db.list_trades(strict=True)
    monkeypatch.setattr(db, "_CONNECTED", False)
    monkeypatch.setattr(db, "mongo_expected", lambda: True)
    assert db.list_trades() == []
    with pytest.raises(RuntimeError):
        db.list_trades(strict=True)
    monkeypatch.setattr(db, "mongo_expected", lambda: False)             # a run with no database at all has no archive
    assert db.list_trades(strict=True) == []


# ------------------------------------------------------------------ the Reports page
def _wire(monkeypatch, book, cfg, archive, records):
    calls = {"archive": [], "records": [], "count": []}
    monkeypatch.setattr(state, "portfolio", lambda: book)
    monkeypatch.setattr(state, "cfg", lambda: cfg)
    monkeypatch.setattr(db, "iter_journal_archive", lambda *a, **k: iter(()))
    def count(listed=False):
        calls["count"].append(listed)
        return 0 if isinstance(archive, Exception) else len(archive)
    monkeypatch.setattr(db, "count_archived_trades", count)

    def list_trades(*a, strict=False, **k):
        calls["archive"].append(strict)
        if isinstance(archive, Exception):
            if strict:
                raise archive
            return []
        return list(archive)

    def read_records(ids):
        calls["records"].append(list(ids))
        if isinstance(records, Exception):
            raise records
        return records
    monkeypatch.setattr(db, "list_trades", list_trades)
    monkeypatch.setattr(db, "read_trade_records", read_records)
    return calls


def test_the_page_lists_it_without_making_it_and_only_a_logged_in_owner_gets_it(tmp_path, monkeypatch, sold):
    from fastapi.testclient import TestClient

    from web import auth, main
    from web.routes import reports_routes
    _, _, real = sold
    book, cfg = _book(tmp_path, real, _trade("MOV.NS", evidence=_moved(1)))
    calls = _wire(monkeypatch, book, cfg, [_trade("OLD.NS").to_dict()], {"s1": copy.deepcopy(real.trade_evidence)})
    paths = reports_routes._generate_all()                               # what a page view makes
    assert trades_full.NAME not in paths and calls == {"archive": [False], "records": [], "count": []}
    assert "OLD.NS" in open(paths["trades"]).read()                      # the plain download still carries the archive
    client = TestClient(main.app)
    assert client.get(f"/reports/download/{trades_full.NAME}", follow_redirects=False).status_code == 303
    monkeypatch.setattr(auth, "current_user", lambda request: {"email": "owner@sourceborn.in", "role": "owner"})
    page = client.get("/reports").text
    assert "trades with buy record.json" in page and "made when you download" in page and "trades.csv" in page
    assert "trades with buy record.csv" not in page and f'href="/reports/download/{trades_full.NAME}"' in page
    count_of = lambda html: html[html.index("trades with buy record.json"):].split("</tr>")[0].replace(" ", "").replace("\n", "")       # noqa: E731
    assert ">2<" in count_of(page) and calls["count"] == []              # the book's own count: no question to the database on a page view
    from trading import paper
    with monkeypatch.context() as full:                                  # a full book has an archive: its listed trades are counted in
        full.setattr(paper, "TRADES_DOC_CAP", 2)
        assert ">3<" in count_of(client.get("/reports").text) and calls["count"] == [True]
    assert calls["records"] == [] and trades_full.NAME + ".json" not in _made(book)
    calls["archive"].clear()
    got = client.get(f"/reports/download/{trades_full.NAME}")
    assert got.status_code == 200 and got.headers["content-type"].startswith("application/json")
    assert f"sourceborn_{trades_full.NAME}.json" in got.headers["content-disposition"]
    assert [(t["ticker"], t["record"]) for t in got.json()["closed_trades"]] == [("OLD.NS", "none"), ("AAA.NS", "stored"), ("MOV.NS", "stored")]
    assert calls["archive"] == [True] and calls["records"] == [["s1"]]     # strict reads, once each, only for this download
    plain = client.get("/reports/download/trades")
    assert plain.headers["content-type"].startswith("text/csv") and "sourceborn_trades.csv" in plain.headers["content-disposition"]


@pytest.mark.parametrize("what", ["archive", "records"])
def test_a_refused_read_gives_no_file_and_leaves_the_other_downloads_whole(tmp_path, monkeypatch, what, caplog):
    import logging

    from fastapi.testclient import TestClient

    from web import auth, main
    book, cfg = _book(tmp_path, _trade("MOV.NS", evidence=_moved(1)))
    refused = RuntimeError("database refused")
    _wire(monkeypatch, book, cfg, refused if what == "archive" else [], refused if what == "records" else {})
    monkeypatch.setattr(auth, "current_user", lambda request: {"email": "owner@sourceborn.in", "role": "owner"})
    client = TestClient(main.app)
    with caplog.at_level(logging.ERROR, logger="web.routes.reports_routes"):
        got = client.get(f"/reports/download/{trades_full.NAME}", follow_redirects=False)
    assert got.status_code == 303 and got.headers["location"] == "/reports?generated=missing"
    assert trades_full.NAME + ".json" not in _made(book)
    # the page says "check engine logs": the failure and its cause are there now
    said = [r for r in caplog.records if trades_full.NAME in r.getMessage()]
    assert len(said) == 1 and "database refused" in str(said[0].exc_info[1])
    assert client.get("/reports/download/trades").status_code == 200 and client.get("/reports").status_code == 200


def test_a_viewer_cannot_download_it(monkeypatch):
    from fastapi.testclient import TestClient

    from web import auth, main
    monkeypatch.setitem(auth.SEEDED_USERS, "viewer@sourceborn.in", {"role": "viewer", "password": "v-test", "name": "Friend"})
    c = TestClient(main.app)
    c.post("/login", data={"email": "viewer@sourceborn.in", "password": "v-test"})
    assert c.get(f"/reports/download/{trades_full.NAME}", follow_redirects=False).status_code == 403
