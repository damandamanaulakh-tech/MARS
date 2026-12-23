"""Row S7 part 1 (EXR-01, 23 Dec 2026): NSE's corporate-action list for every
equity, one call a day, held as one snapshot that is replaced whole - and the
per-name ask that never worked for a symbol with an "&"."""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from trading import corporate_actions as ca

TODAY = ca._ist_date(datetime.utcnow())


def _nse(d: date) -> str:
    return d.strftime("%d-%b-%Y")


def _row(symbol="BOSCHLTD", ex=TODAY, subject="Bonus 3:1", **kw):
    # the shape NSE answered with on 23 Dec 2026
    return {"symbol": symbol, "series": "EQ", "ind": "-", "faceVal": "10", "subject": subject, "exDate": _nse(ex),
            "recDate": _nse(ex), "bcStartDate": "-", "bcEndDate": "-", "ndStartDate": "-", "ndEndDate": "-",
            "comp": symbol, "isin": "INE323A01026", "caBroadcastDate": None, **kw}


SPLIT = "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(ca, "committed_rows", lambda symbol, path=None: [])     # only the live sources here
    monkeypatch.setattr(ca, "_WINDOW", {})
    monkeypatch.setattr(ca, "_FETCHED", {})
    monkeypatch.setattr(ca, "_STORE_READER", None)


def _hold(rows, day=TODAY):
    snap = ca.fetch_nse_window(day, get=lambda url: rows)
    assert ca.set_window(snap)
    return snap


# ---- the ask

def test_one_call_covers_two_weeks_back_and_a_month_ahead():
    asked = []
    snap = ca.fetch_nse_window(date(2026, 12, 23), get=lambda url: (asked.append(url), [_row()])[1])
    assert asked == ["https://www.nseindia.com/api/corporates-corporateActions?index=equities"
                     "&from_date=09-12-2026&to_date=22-01-2027"]
    assert snap["day"] == "2026-12-23" and snap["from"] == "2026-12-09" and snap["to"] == "2027-01-22"
    assert snap["rows"][0]["source"] == "nse_api" and "comp" not in snap["rows"][0]     # only what is read is kept


@pytest.mark.parametrize("answer", [None, [], {}, "blocked", [{"symbol": "X"}], [{"symbol": "X", "exDate": "-", "subject": "Bonus 1:1"}], [None, 7]])
def test_no_usable_list_is_not_an_answer(answer):
    assert ca.fetch_nse_window(TODAY, get=lambda url: answer) is None


def test_a_call_that_raises_is_not_an_answer():
    def boom(url):
        raise OSError("reset")
    assert ca.fetch_nse_window(TODAY, get=boom) is None


@pytest.mark.parametrize("symbol,sent", [("M&M.NS", "M%26M"), ("GVT&D", "GVT%26D"), ("J&KBANK.NS", "J%26KBANK"),
                                         ("TCS.NS", "TCS"), ("BAJAJ-AUTO.NS", "BAJAJ-AUTO")])
def test_a_symbol_with_an_ampersand_is_sent_whole(symbol, sent):
    """NSE read "M&M" as "M" and answered 200 with nothing: "no actions"."""
    asked = []
    ca.fetch_nse_actions(symbol, get=lambda url: (asked.append(url), [])[1])
    assert asked[0].endswith("&symbol=" + sent)


# ---- the snapshot

def test_the_held_list_reaches_the_adjuster_the_dividends_and_the_single_lookup():
    _hold([_row(subject=SPLIT), _row(), _row("TCS", TODAY + timedelta(days=5), "Interim Dividend - Rs 11 Per Share")])
    acts = ca.actions_for_many(["BOSCHLTD.NS", "TCS.NS"])
    assert [(a["kind"], a["ratio"]) for a in acts["BOSCHLTD"]] == [("split+bonus", 20.0)] and acts["TCS"] == []
    assert ca.actions_for("BOSCHLTD.NS")[0]["ratio"] == 20.0
    assert ca.dividends_for_many(["TCS.NS"])["TCS"][0]["amount"] == 11.0
    assert ca.actions_for_many(["INFY.NS"]) == {"INFY": []}


def test_the_same_rows_from_two_sources_count_once():
    rows = [{**_row(subject=SPLIT), "source": "nse_api"}, {**_row(), "source": "nse_api"}]
    ca.set_store_reader(lambda syms: list(rows))
    ca.remember_rows("BOSCHLTD", rows)
    _hold(rows)
    assert [a["ratio"] for a in ca.actions_for_many(["BOSCHLTD"])["BOSCHLTD"]] == [20.0]


def test_a_ratio_nse_has_corrected_is_read_from_the_newer_list():
    """The store keeps both wordings of one ex-date for good; the first used to win."""
    ca.set_store_reader(lambda syms: [{**_row(subject="Bonus 1:1"), "source": "nse_api"}])
    assert ca.actions_for_many(["BOSCHLTD"])["BOSCHLTD"][0]["ratio"] == 2.0
    _hold([_row(subject="Bonus 4:1")])
    assert ca.actions_for_many(["BOSCHLTD"])["BOSCHLTD"][0]["ratio"] == 5.0
    assert ca.actions_for("BOSCHLTD")[0]["ratio"] == 5.0


def test_a_new_list_replaces_the_old_one_whole():
    """A row NSE moved to another date must not stay for a stock bought later."""
    _hold([_row(ex=TODAY)], day=TODAY - timedelta(days=1))
    _hold([_row(ex=TODAY + timedelta(days=7))])
    assert [a["ex_date"] for a in ca.actions_for_many(["BOSCHLTD"])["BOSCHLTD"]] == [(TODAY + timedelta(days=7)).isoformat()]
    # and an older list never replaces a newer one
    old = ca.fetch_nse_window(TODAY - timedelta(days=2), get=lambda url: [_row("OLD")])
    assert ca.set_window(old) is False and ca.window_info()["day"] == TODAY.isoformat()


def test_a_list_over_a_week_old_is_not_read():
    _hold([_row()], day=TODAY - timedelta(days=ca.WINDOW_MAX_AGE_DAYS))
    assert ca.window_rows("BOSCHLTD")
    ca.clear_window()
    _hold([_row()], day=TODAY - timedelta(days=ca.WINDOW_MAX_AGE_DAYS + 1))
    assert ca.window_rows("BOSCHLTD") == [] and ca.actions_for_many(["BOSCHLTD"]) == {"BOSCHLTD": []}


@pytest.mark.parametrize("junk", [None, {}, [], "x", {"schema": 2, "day": "2026-12-23", "rows": []},
                                  {"schema": 1, "day": "junk", "rows": []}, {"schema": 1, "day": "2026-12-23"}])
def test_a_shape_this_module_did_not_write_is_refused(junk):
    _hold([_row()])
    assert ca.set_window(junk) is False
    assert ca.window_rows("BOSCHLTD")


def test_with_nothing_held_every_reader_answers_as_before():
    assert ca.window_info() == {"day": None, "at": None, "from": None, "to": None, "rows": 0}
    assert ca.window_rows("TCS") == [] and ca.actions_for_many(["TCS.NS"]) == {"TCS": []}
