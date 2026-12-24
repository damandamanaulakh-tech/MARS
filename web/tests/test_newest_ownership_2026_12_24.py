"""NEW-44 (owner, 24 Dec 2026: "Use newest ownership"): the valuation reads the foreign and
Indian institutions' holdings from NSE's newest filing, not from the file of August 2026."""
import csv
from pathlib import Path

import pandas as pd
import pytest

from trading import company_facts as cf, macro_feeds, valuation_exit as VE
from trading.valuation import pipeline
from web import company_facts_job as job, db, state, valuation_chain_view as cv, valuation_exit_feed as feed

ROOT = Path(__file__).resolve().parents[2]
#: NSE's filings of LENSKART as read on 23 Dec 2026
LENSKART = [{"quarter": "2026-09-30", "submitted": "2026-10-20", "promoter_pct": 17.52, "public_pct": 82.06, "trust_pct": 0.42, "fii_pct": 18.26, "dii_pct": 26.82},
            {"quarter": "2026-06-30", "submitted": "2026-07-20", "promoter_pct": 17.53, "public_pct": 82.05, "trust_pct": 0.42, "fii_pct": 12.76, "dii_pct": 23.57}]


@pytest.fixture(autouse=True)
def told():
    """{symbol: rows} the database would answer with; `asked` counts the reads."""
    box = {"rows": {}, "asked": []}

    def reader(symbols):
        box["asked"].append(list(symbols))
        return {s: {"quarters": box["rows"][s]} for s in symbols if s in box["rows"]}
    cv.clear_feed_cache(); cf.set_reader(reader)
    yield box
    cv.clear_feed_cache(); cf.set_reader(None)


def held(symbol, base="2026-03-31"):
    cf.warm([symbol])
    return macro_feeds.inst_holding(symbol, base)


def test_the_newest_filing_is_the_end_and_the_year_end_stays_the_start(told):
    assert held("LENSKART") == (19.74, 36.33, "2026-03-31", "2026-06-30")                    # nothing stored: the file of August
    cf.set_reader(cf._reader); told["rows"]["LENSKART"] = LENSKART
    assert held("LENSKART") == (19.74, 45.08, "2026-03-31", "2026-09-30")
    assert held("LENSKART.NS")[1] == 45.08 and held("lenskart")[1] == 45.08
    assert held("LENSKART", "2026-07-10") == (36.33, 45.08, "2026-06-30", "2026-09-30")
    assert held("LENSKART", "2025-12-31") is None and held("LENSKART", "") is None and held("NO_SUCH_NAME") is None


def test_a_company_the_august_file_lacks_is_read_from_its_own_filings(told):
    told["rows"]["NEWCO"] = [dict(LENSKART[0]), {**LENSKART[1], "quarter": "2026-03-31"}]
    assert held("NEWCO") == (36.33, 45.08, "2026-03-31", "2026-09-30")


@pytest.mark.parametrize("wrong", [
    {"fii_pct": 182.6},                                 # a slip of the decimal
    {"fii_pct": 60.0},                                  # more than the whole public part holds
    {"fii_pct": None}, {"dii_pct": None}, {"fii_pct": -1.0}, {"public_pct": None},
    {"public_pct": 72.06}, {"public_pct": 92.06},       # the owners do not add up to everyone
    {"trust_pct": None, "public_pct": 72.5},            # its own filing says 90 and names no trust: only the August file may
    {"quarter": "?"}, {"quarter": "2027-09-30"}, {"quarter": "2026-11-30"},     # a quarter that had not ended when it was told
    {"quarter": "2062-09-30", "submitted": None}])
def test_a_filing_that_does_not_add_up_is_passed_over(told, wrong):
    told["rows"]["LENSKART"] = [{**LENSKART[0], **wrong}, LENSKART[1]]
    assert held("LENSKART") == (19.74, 36.33, "2026-03-31", "2026-06-30")


def test_every_row_of_the_august_file_is_still_read():
    """Employee trusts are not in that file: Swiggy's owners add up to 94.4 there."""
    with open(ROOT / "data/shareholding_institutional.csv", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 386
    for r in rows:
        assert macro_feeds._inst_share({**r, "_first": "0"}) == pytest.approx(float(r["fii_pct"]) + float(r["dii_pct"]), abs=1e-3), r["symbol"]
    swiggy = next(r for r in rows if r["symbol"] == "SWIGGY")
    assert macro_feeds._inst_share(swiggy) is None and macro_feeds._inst_share({**swiggy, "public_pct": 84.0, "_first": "0"}) is None


def test_a_bad_filing_does_not_hide_the_august_row_of_its_quarter(told):
    told["rows"]["LENSKART"] = [{**LENSKART[1], "public_pct": None}]
    assert held("LENSKART") == (19.74, 36.33, "2026-03-31", "2026-06-30")
    told["rows"]["LENSKART"] = [{**LENSKART[1], "quarter": "2026-03-31", "dii_pct": None}]; cf.set_reader(cf._reader)
    assert held("LENSKART")[0] == 19.74


def test_a_fault_is_not_kept_as_no_filing(told, monkeypatch):
    """Review: one failed read on the Scan page gave June's figure for 15 minutes on a healthy database."""
    good, down = {"LENSKART": {"quarters": LENSKART}}, [True]

    def docs(symbols, strict=False):
        if down[0]:
            if strict:
                raise RuntimeError("no answer")
            return {}
        return {s: good[s] for s in symbols if s in good}
    monkeypatch.setattr(db, "load_company_facts", docs); monkeypatch.setattr(job, "_newest", lambda feed: None)
    cf.set_reader(job.read)
    assert cf.warm(["LENSKART"]) is False and macro_feeds.inst_holding("LENSKART", "2026-03-31")[1] == 36.33
    down[0] = False
    assert cf.warm(["LENSKART"]) is False                                                      # a page does not ask a sick database once a stock: a minute's rest
    assert cf.warm(["LENSKART"], at_once=True) is True and macro_feeds.inst_holding("LENSKART", "2026-03-31")[1] == 45.08
    cf.set_reader(job.read); down[0] = True; cf.warm(["LENSKART"]); down[0] = False
    monkeypatch.setattr(cf, "_fault_until", 0.0)
    assert cf.warm(["LENSKART"]) is True


def _render(monkeypatch):
    monkeypatch.setattr(cv._RENDER, "ctx", cv._Render(240.0, 0.0), raising=False)


def test_the_valuation_never_asks_the_database_past_its_guard(told, monkeypatch):
    told["rows"]["LENSKART"] = LENSKART
    assert macro_feeds.inst_holding("LENSKART", "2026-03-31")[1] == 36.33 and told["asked"] == []         # it asks nothing itself
    _render(monkeypatch)
    cv._gate().down = True
    assert cv._inst_inputs("LENSKART.NS", "2026-03-31")["inst_holding_end"] == 36.33 and told["asked"] == []   # the guard is closed: the file answers
    _render(monkeypatch)                                                                                   # the next render, seconds later
    assert cv._inst_inputs("LENSKART.NS", "2026-03-31")["inst_holding_end_date"] == "2026-09-30" and told["asked"] == [["LENSKART"]]


def _prices(monkeypatch):
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "history_docs", lambda t, **k: {x: {"candles": [["2026-12-22", 1, 1, 1, 1, 1]]} for x in t})


@pytest.mark.parametrize("wait", [0.0, 2.1, 9.0])
def test_a_slow_ownership_read_never_costs_a_price(told, monkeypatch, wait):
    """Review: a read of 2 seconds closed the gate for prices too, and the day's targets were gone."""
    import time
    told["rows"]["LENSKART"], clock = LENSKART, [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    was = cf._reader
    cf.set_reader(lambda s: clock.__setitem__(0, clock[0] + wait) or was(s))
    _prices(monkeypatch); _render(monkeypatch)
    for t in ("LENSKART.NS", "TCS.NS"):
        assert list(cv._prefetch_closes([t])) == [t]
        cv._inst_inputs(t, "2026-03-31")
    assert not cv._gate().down and cv._inst_inputs("LENSKART.NS", "2026-03-31")["inst_holding_end"] == 45.08
    assert told["asked"] == ([["LENSKART"]] if wait > 8 else [["LENSKART"], ["TCS"]])                      # over 8 seconds: not asked again on this render


def test_a_failed_ownership_read_never_costs_a_price_and_is_not_repeated(told, monkeypatch):
    asked = []
    cf.set_reader(lambda s: asked.append(s) or 1 / 0)
    _prices(monkeypatch); _render(monkeypatch)
    for t in ("LENSKART.NS", "TCS.NS"):
        assert list(cv._prefetch_closes([t])) == [t] and cv._inst_inputs(t, "2026-03-31")["inst_holding_end_date"] == "2026-06-30"
    assert asked == [["LENSKART"]] and not cv._gate().down


def test_one_read_for_a_whole_batch(told, monkeypatch):
    told["rows"]["LENSKART"] = LENSKART
    _prices(monkeypatch); _render(monkeypatch)
    names = ["LENSKART.NS", "TCS.NS", "KEC.NS"]
    assert list(cv._prefetch_closes(names)) == names
    for t in names:
        cv._inst_inputs(t, "2026-03-31")
    assert told["asked"] == [["LENSKART", "TCS", "KEC"]]


def test_the_evening_job_reads_every_stock_once_even_a_minute_after_a_fault(told, monkeypatch):
    from web import scheduler
    told["rows"]["LENSKART"] = LENSKART
    names = ["LENSKART.NS"] + [f"X{k}.NS" for k in range(60)]
    monkeypatch.setattr(feed, "precompute_scope", lambda p, cap: (names, [])); monkeypatch.setattr(feed, "current_doc", lambda: {})
    monkeypatch.setattr(scheduler, "_valuation_busy", lambda: ("", "")); monkeypatch.setattr(cv, "_index_series", lambda f: None)
    _prices(monkeypatch)
    seen = []
    monkeypatch.setattr(cv, "row_for", lambda t, *a, **k: seen.append((t, cv._inst_inputs(t, "2026-03-31")["inst_holding_end"])) or {})
    monkeypatch.setattr(feed, "record_from_row", lambda t, *a, **k: {"asof": "2026-12-22"}); monkeypatch.setattr(db, "save_settings", lambda *a, **k: None)
    monkeypatch.setattr(cf, "_fault_until", 1e12)
    scheduler._valuation_precompute_body("test", None, state.cfg(), lambda *a, **k: None)
    assert len(seen) == 61
    assert seen[0] == ("LENSKART.NS", 45.08) and told["asked"] == [[n[:-3] for n in names]]


def _record(symbol, monkeypatch):
    """The record a buy reads, built the way the 16:50 job builds it."""
    closes = pd.Series([700.0] * 299 + [712.05], index=pd.bdate_range(end="2026-12-22", periods=300))
    monkeypatch.setattr(cv, "_peers", lambda *a, **k: {}, raising=False)
    cv.clear_feed_cache()
    row = cv.row_for(symbol + ".NS", state.cfg(), None, closes=closes, price_source="store", tested_rule=True)
    return row, feed.record_from_row(symbol + ".NS", row, closes, None, state.cfg())


def test_the_target_of_a_new_buy_moves_with_the_newest_filing(told, monkeypatch):
    row, old = _record("LENSKART", monkeypatch)
    cf.set_reader(cf._reader); told["rows"]["LENSKART"] = LENSKART
    now, new = _record("LENSKART", monkeypatch)
    held_ = [r["detail"]["cases"]["base"]["cells"]["E82"] for r in (row, now)]
    assert held_ == [pytest.approx(36.33 - 19.74), pytest.approx(45.08 - 19.74)]                          # percentage points since the year end
    assert now["macro_inputs"]["inst_holding_end_date"] == "2026-09-30" and (old["ownership_to"], new["ownership_to"]) == ("2026-06-30", "2026-09-30")
    assert new["base_target"] > old["base_target"] and 1.02 < new["base_target"] / old["base_target"] < 1.06
    # half a percent of the P/E a point, added to the other parts of the bridge
    total = [r["detail"]["cases"]["base"]["cells"] for r in (row, now)]
    assert {k for k in total[0] if total[0][k] != total[1][k]} >= {"E81", "E82"}
    assert {k: old[k] for k in ("range_status", "asof", "method")} == {k: new[k] for k in ("range_status", "asof", "method")}
    today = VE.as_date(new["asof"])
    assert VE.target_from_record(new, 712.05, today)[0] == pytest.approx(new["base_target"], abs=0.01) or new["verdict"] not in VE.JUDGED


def test_a_bank_valued_on_its_book_does_not_move(told, monkeypatch):
    rows = [{"quarter": "2026-09-30", "submitted": "2026-10-20", "promoter_pct": 0.0, "public_pct": 100.0, "trust_pct": 0.0, "fii_pct": 40.0, "dii_pct": 45.0}]
    _row, old = _record("SBIN", monkeypatch)
    cf.set_reader(cf._reader); told["rows"]["SBIN"] = rows
    now, new = _record("SBIN", monkeypatch)
    assert now["macro_inputs"]["inst_holding_end"] == 85.0 and new["base_target"] == old["base_target"]


def test_the_engine_reads_no_ownership_itself():
    for name in ("engine", "risk", "orders", "exits", "danger", "valuation_exit"):
        assert "company_facts" not in (ROOT / f"trading/{name}.py").read_text(), name
    assert pipeline.statement_symbols()
