"""Row S7 part 1 (EXR-01, 23 Dec 2026): NSE's corporate-action list for every
equity, one call a day, held as one snapshot that is replaced whole - and the
per-name ask that never worked for a symbol with an "&"."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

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
    assert ca.window_info() == {"day": None, "at": None, "from": None, "to": None, "rows": 0, "in_use": False}
    assert ca.window_rows("TCS") == [] and ca.actions_for_many(["TCS.NS"]) == {"TCS": []}


# ---- review of 23 Dec: NSE's newest answer speaks alone for the dates it covers

def _own(rows, minutes=0, remember=True):
    """The stock's own answer, read `minutes` after now (negative = before)."""
    at = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
    out = [{**r, "read_at": at} for r in ca.fetch_nse_actions("BOSCHLTD", get=lambda url: rows)]
    if remember:
        ca.remember_rows("BOSCHLTD", out)
    return out


def _got():
    return [(r["ex_date"], r["ratio"]) for r in ca.actions_for_many(["BOSCHLTD.NS"])["BOSCHLTD"]]


DAY = TODAY.isoformat()


def test_a_newer_own_answer_beats_an_older_list_on_the_date_and_on_the_ratio():
    _hold([_row(subject="Bonus 1:3")], day=TODAY - timedelta(days=1))
    later = TODAY + timedelta(days=9)
    _own([_row(subject="Dividend - Rs 5 Per Share", ex=TODAY - timedelta(days=200)), _row(subject="Bonus 1:3", ex=later)], minutes=5)
    assert _got() == [(later.isoformat(), pytest.approx(4 / 3))]            # moved: nothing is due today
    _own([_row(subject="Bonus 1:2")], minutes=5)
    assert _got() == [(DAY, 1.5)]                                          # corrected


def test_a_newer_list_beats_an_older_own_answer_in_its_range_and_only_there():
    old = TODAY - timedelta(days=60)
    _own([_row(subject="Bonus 1:1", ex=old), _row(subject="Bonus 1:3")], minutes=-60)
    _hold([_row(subject="Bonus 1:3", ex=TODAY + timedelta(days=9))])
    assert _got() == [(old.isoformat(), 2.0), ((TODAY + timedelta(days=9)).isoformat(), pytest.approx(4 / 3))]


def test_one_action_named_differently_in_two_answers_counts_once():
    ca.set_store_reader(lambda syms: [_row(subject="Bonus 1:1")])           # stored before the stamp existed
    _hold([_row(subject="Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 5/- Per Share")])
    assert _got() == [(DAY, 2.0)]                                          # not 4
    ca.set_store_reader(lambda syms: [_row(subject="Dividend - Rs 5 Per Share")])
    _hold([_row(subject="Interim Dividend - Rs 5 Per Share")])
    assert [d["amount"] for d in ca.dividends_for_many(["BOSCHLTD"])["BOSCHLTD"]] == [5.0]     # not 10
    ca.set_store_reader(lambda syms: [_row(subject="Dividend - Rs 50 Per Share")])
    assert [d["amount"] for d in ca.dividends_for_many(["BOSCHLTD"])["BOSCHLTD"]] == [5.0]     # not the older 50


def test_an_answer_that_does_not_name_the_stock_overrules_nothing():
    """A renamed stock is missing from the list and gets an empty own answer;
    a record the app already has must not disappear for that."""
    _own([_row(subject="Bonus 1:1")], minutes=-60)
    _hold([_row(symbol="OTHER")])
    assert _got() == [(DAY, 2.0)]
    stored = _own([_row(subject="Bonus 1:1")], minutes=-60)
    ca.set_store_reader(lambda syms: stored)
    ca.remember_rows("BOSCHLTD", ca.fetch_nse_actions("BOSCHLTD", get=lambda url: []))
    assert _got() == [(DAY, 2.0)]


def test_a_row_dropped_from_the_stocks_own_newer_answer_is_dropped():
    older = _own([_row(subject="Bonus 1:1")], minutes=-1440, remember=False)
    newer = _own([_row(subject="Dividend - Rs 5 Per Share", ex=TODAY - timedelta(days=100))], remember=False)
    ca.set_store_reader(lambda syms: older + newer)
    assert _got() == []


def test_a_list_over_a_week_old_overrules_nothing():
    _hold([_row(subject="Bonus 4:1")], day=TODAY - timedelta(days=8))
    assert ca.window_info()["in_use"] is False
    _own([_row(subject="Bonus 1:1")], minutes=-60)
    assert _got() == [(DAY, 2.0)]


def test_the_trade_check_reads_the_same_rows_as_the_adjuster(monkeypatch):
    from web import trade_audit
    ca.set_store_reader(lambda syms: [_row(subject="Bonus 1:1")])
    _hold([_row(subject="Bonus 4:1")])
    monkeypatch.setattr(trade_audit, "_nse_rows", lambda sym: None)
    assert [r["ratio"] for r in ca.parse_rows(trade_audit.ca_rows_for("BOSCHLTD.NS"))] == [5.0] == [r for _, r in _got()]
    monkeypatch.setattr(trade_audit, "_nse_rows", lambda sym: _own([_row(subject="Bonus 9:1")], minutes=5, remember=False))
    assert [r["ratio"] for r in ca.parse_rows(trade_audit.ca_rows_for("BOSCHLTD.NS"))] == [10.0]


def test_one_answer_carries_one_read_stamp():
    before = datetime.now(timezone.utc).isoformat()
    rows = ca.fetch_nse_actions("BOSCHLTD", get=lambda url: [_row(), _row(subject=SPLIT)])
    stamps = {r["read_at"] for r in rows}
    assert len(stamps) == 1 and before <= stamps.pop() <= datetime.now(timezone.utc).isoformat()


def test_a_bonus_already_applied_is_not_applied_again_when_nse_moves_its_date(tmp_path, monkeypatch):
    """Second review: the holding took a 1:2 bonus on 17 Dec and carries only
    the key (the trade check's correction leaves no more); NSE's newest answer
    names 21 Dec instead. The overruled row must still tell the adjuster that
    this ratio was applied two sessions ago."""
    from freezegun import freeze_time
    from trading.config import Config
    from trading.engine import TradingEngine
    from trading.paper import PaperPosition, Portfolio
    monkeypatch.setattr(Portfolio, "save", lambda self, *a, **k: True)
    cfg = Config(state_dir=str(tmp_path), mode="nifty200_momentum"); cfg.apply_mode_preset()
    p = Portfolio.fresh(cfg); eng = TradingEngine(cfg, p)
    pos = PaperPosition(ticker="XYZ.NS", qty=150, entry_price=100 / 1.5, entry_date=datetime(2026, 12, 1, 5), sector="IT",
                        peak_price=70.0, entry_score=70, reasoning="t", mode="nifty200_momentum", stop_price=63.0, target_price=80.0)
    pos.ca_applied = ["XYZ|2026-12-17"]
    p.positions = {"XYZ.NS": pos}
    old = {"symbol": "XYZ", "exDate": "17-Dec-2026", "subject": "Bonus 1:2", "source": "nse_api", "read_at": "2026-12-16T03:20:00+00:00"}
    new = [{**old, "exDate": "21-Dec-2026", "read_at": "2026-12-18T13:10:00+00:00"},
           {**old, "exDate": "03-Aug-2026", "subject": "Dividend - Rs 1 Per Share", "read_at": "2026-12-18T13:10:00+00:00"}]
    ca.set_store_reader(lambda syms: [dict(r) for r in [old, *new]])
    replaced: dict = {}
    assert [r["ex_date"] for r in ca.actions_for_many(["XYZ.NS"], replaced)["XYZ"]] == ["2026-12-21"]
    assert [r["ex_date"] for r in replaced["XYZ"]] == ["2026-12-17"]
    for day in (21, 22, 23):
        now = datetime(2026, 12, day, 4, 30)
        with freeze_time(now):
            eng.apply_corporate_actions(today=date(2026, 12, day), now=now)
    assert pos.qty == 150 and pos.ca_applied == ["XYZ|2026-12-17"]
