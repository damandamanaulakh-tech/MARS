"""NEW-44 (owner, 24 Dec 2026: "Use newest ownership"): the valuation reads the foreign and
Indian institutions' holdings from NSE's newest filing, not from the file of August 2026."""
import csv
from pathlib import Path

import pandas as pd
import pytest

from trading import company_facts as cf, macro_feeds, valuation_exit as VE
from trading.valuation import pipeline
from web import db, state, valuation_chain_view as cv, valuation_exit_feed as feed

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
    {"quarter": "?"}])
def test_a_filing_that_does_not_add_up_is_passed_over(told, wrong):
    told["rows"]["LENSKART"] = [{**LENSKART[0], **wrong}, LENSKART[1]]
    assert held("LENSKART") == (19.74, 36.33, "2026-03-31", "2026-06-30")


def test_every_row_of_the_august_file_is_still_read():
    """Employee trusts are not in that file: Swiggy's owners add up to 94.4 there."""
    with open(ROOT / "data/shareholding_institutional.csv", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 386
    for r in rows:
        assert macro_feeds._inst_share(r) == pytest.approx(float(r["fii_pct"]) + float(r["dii_pct"]), abs=1e-3), r["symbol"]
    assert macro_feeds._inst_share({"promoter_pct": 5.0, "public_pct": 84.0, "fii_pct": 1.0, "dii_pct": 1.0}) is None


def test_the_valuation_never_asks_the_database_past_its_guard(told, monkeypatch):
    told["rows"]["LENSKART"] = LENSKART
    assert macro_feeds.inst_holding("LENSKART", "2026-03-31")[1] == 36.33 and told["asked"] == []         # it asks nothing itself
    monkeypatch.setattr(cv._RENDER, "ctx", cv._Render(5.0, 0.0), raising=False)
    cv._gate().down = True
    assert cv._inst_inputs("LENSKART.NS", "2026-03-31")["inst_holding_end"] == 36.33 and told["asked"] == []   # the guard is closed: the file answers
    cv._gate().down = False; cv.clear_feed_cache()
    assert cv._inst_inputs("LENSKART.NS", "2026-03-31")["inst_holding_end_date"] == "2026-09-30" and told["asked"] == [["LENSKART"]]


def test_one_read_for_a_whole_batch(told, monkeypatch):
    told["rows"]["LENSKART"] = LENSKART
    monkeypatch.setattr(db, "is_connected", lambda: False)
    monkeypatch.setattr(cv._RENDER, "ctx", cv._Render(5.0, 0.0), raising=False)
    cv._prefetch_closes(["LENSKART.NS", "TCS.NS", "KEC.NS"])
    for t in ("LENSKART.NS", "TCS.NS", "KEC.NS"):
        cv._inst_inputs(t, "2026-03-31")
    assert told["asked"] == [["LENSKART", "TCS", "KEC"]]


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
    assert now["macro_inputs"]["inst_holding_end_date"] == "2026-09-30"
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
