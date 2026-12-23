"""Row S29 (VAL-17): a valuation target is not used across a split or bonus
that the statements behind it do not carry - at the buy and at the later
re-target - and not when the app cannot know."""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from trading import corporate_actions as ca
from trading import valuation_exit as VE
from trading.tests.test_valuation_exit_2026_10_21 import (  # noqa: F401  (readers is a fixture)
    NOW_BUY, _bars, _engine, _hist, _journal, _legacy, _month_levels, _pick, _rec, readers)

BUY_DAY = VE.as_date("2026-10-21")
BONUS = {"symbol": "TCS", "ex_date": "2026-06-04", "kind": "bonus", "ratio": 2.0, "subject": "Bonus 1:1"}
SPLIT = {"symbol": "TCS", "ex_date": "2026-10-21", "kind": "split", "ratio": 10.0, "subject": "Split 10 to 1"}


def _log(*rows, day="2026-10-20", start="2024-09-20"):
    return {"schema": 1, "day": day, "from": start, "rows": list(rows)}


@pytest.fixture
def known(monkeypatch):
    def put(*rows, **kw):
        monkeypatch.setattr(ca, "_SHARE_LOG", _log(*rows, **kw))
    monkeypatch.setattr(ca, "_WINDOW", {})
    put()
    return put


# ---- the rule

def test_no_action_since_the_statements_lets_the_base_stand(known):
    assert VE.share_basis(_rec(), "TCS.NS", BUY_DAY) == {}


@pytest.mark.parametrize("row,refused", [
    (BONUS, True), (SPLIT, True),
    ({**BONUS, "ex_date": "2026-03-31"}, False),            # the year-end's own share count carries it
    ({**BONUS, "ex_date": "2026-04-01"}, True),
    ({**BONUS, "ex_date": "2026-10-22"}, False),            # not yet: today's price is still on the old basis
    ({**BONUS, "symbol": "INFY"}, False),
    ({**BONUS, "kind": "consolidation", "ratio": 0.1}, True)])
def test_an_action_after_the_year_end_and_up_to_today_refuses_it(known, row, refused):
    known(row)
    got = VE.share_basis(_rec(), "TCS.NS", BUY_DAY)
    assert (got.get("reason") == "share_action_after_statements") is refused
    if refused:
        assert got["ex_date"] == row["ex_date"] and got["statement_period_end"] == "2026-03-31" and got["ratio"] == row["ratio"]


def test_a_newer_year_of_statements_lets_the_base_stand_again(known):
    known(BONUS)
    assert VE.share_basis(_rec(statement_period_end="2027-03-31"), "TCS.NS", date(2027, 6, 1))["reason"] == "share_actions_not_known"
    known(BONUS, day="2027-05-31", start="2025-05-01")
    assert VE.share_basis(_rec(statement_period_end="2027-03-31"), "TCS.NS", date(2027, 6, 1)) == {}


@pytest.mark.parametrize("log,why", [
    ({}, "share_actions_not_known"),
    (_log(start="2026-04-15"), "statements_older_than_the_list"),                      # does not reach back to the year-end
    (_log(day="2026-10-13"), "share_actions_not_known"),                        # eight days old
    (_log(day="2026-10-14"), None)])
def test_when_the_app_cannot_know_the_base_is_not_used(monkeypatch, log, why):
    monkeypatch.setattr(ca, "_WINDOW", {}); monkeypatch.setattr(ca, "_SHARE_LOG", log)
    assert VE.share_basis(_rec(), "TCS.NS", BUY_DAY).get("reason") == why


@pytest.mark.parametrize("value", [None, "", "junk"])
def test_a_record_that_names_no_year_is_not_used(known, value):
    assert VE.share_basis(_rec(statement_period_end=value), "TCS.NS", BUY_DAY) == {"reason": "statement_date_unknown"}
    assert VE.share_basis(None, "TCS.NS", BUY_DAY) == {"reason": "statement_date_unknown"}


def _window(day, rows, start):
    snap = {"schema": 1, "day": day, "from": start, "to": "2026-12-31", "at": "", "rows": rows}
    return {**snap, "by_symbol": {"TCS": rows}}


def test_the_days_window_carries_the_list_on_when_the_two_touch(monkeypatch):
    row = {"symbol": "TCS", "exDate": "20-Oct-2026", "subject": "Bonus 1:1", "source": "nse_api"}
    monkeypatch.setattr(ca, "_SHARE_LOG", _log(day="2026-10-10"))
    monkeypatch.setattr(ca, "_WINDOW", _window("2026-10-21", [row], "2026-10-07"))
    assert VE.share_basis(_rec(), "TCS.NS", BUY_DAY)["ex_date"] == "2026-10-20"
    # a gap between the two is a gap in what is known
    monkeypatch.setattr(ca, "_WINDOW", _window("2026-10-21", [row], "2026-10-12"))
    assert VE.share_basis(_rec(), "TCS.NS", BUY_DAY)["reason"] == "share_actions_not_known"


def test_one_action_named_by_both_lists_is_one_action(monkeypatch):
    monkeypatch.setattr(ca, "_SHARE_LOG", _log({**BONUS, "ex_date": "2026-10-20"}))
    monkeypatch.setattr(ca, "_WINDOW", _window("2026-10-21", [
        {"symbol": "TCS", "exDate": "20-Oct-2026", "subject": "Bonus 1:1", "source": "nse_api"}], "2026-10-07"))
    assert len(ca.share_actions_between("TCS.NS", "2026-03-31", BUY_DAY)) == 1


# ---- the buy

def test_a_buy_after_a_split_does_not_take_a_target_ten_times_too_high(tmp_path, readers, known):
    """The reproduced fault: base 980 from the old share count, a 100 share."""
    readers["records"]["TCS.NS"] = _rec(base=980.0)
    e, pick = _engine(tmp_path), _pick()
    known()
    assert e._target_for(pick, 100.0, now=NOW_BUY) == 980.0                    # nothing known since: the base stands
    known(SPLIT)
    pick = _pick()
    target = e._target_for(pick, 100.0, now=NOW_BUY)
    assert 100.0 < target <= 160.0                                             # k x ATR, inside its band
    assert pick["val_target"] == {"source": "k_atr", "reason": "share_action_after_statements", "k_atr_target": target}
    assert pick["target_diag"]["valuation"] == "share_action_after_statements"
    assert pick["target_diag"]["valuation_detail"]["ex_date"] == "2026-10-21"
    assert pick["target_diag"]["valuation_detail"]["ratio"] == 10.0


def test_a_buy_while_the_list_is_unknown_takes_k_atr(tmp_path, readers, monkeypatch, known):
    readers["records"]["TCS.NS"] = _rec()
    monkeypatch.setattr(ca, "_SHARE_LOG", {})
    pick = _pick()
    target = _engine(tmp_path)._target_for(pick, 100.0, now=NOW_BUY)
    assert pick["val_target"]["reason"] == "share_actions_not_known" and target == pick["val_target"]["k_atr_target"]
    assert "valuation_detail" not in pick["target_diag"]


def test_a_base_that_was_refused_anyway_keeps_its_own_reason(tmp_path, readers, known):
    readers["records"]["TCS.NS"] = _rec(base=101.0)
    known(SPLIT)
    pick = _pick()
    _engine(tmp_path)._target_for(pick, 100.0, now=NOW_BUY)
    assert pick["val_target"]["reason"] == "below_margin"


# ---- the later re-target (the buy check alone was undone within one pass)

def _held(e):
    pos = _legacy()                                    # bought after the split: it absorbed nothing
    pos.val_target = {"source": "k_atr", "reason": "share_action_after_statements", "k_atr_target": 120.0}
    e.portfolio.positions[pos.ticker] = pos
    return pos


def test_a_holding_bought_after_the_split_is_not_retargeted_to_the_old_base(tmp_path, readers, known):
    e = _engine(tmp_path); pos = _held(e)
    readers["levels"].series = _month_levels()
    readers["records"][pos.ticker] = _rec(base=980.0, ticker=pos.ticker)
    known({**SPLIT, "symbol": ca.bare(pos.ticker)})
    e._valuation_pass({pos.ticker: 101.0}, _hist(100.0), datetime(2026, 10, 21, 5, 0))
    assert pos.target_price == 120.0 and pos.val_target["source"] == "k_atr"
    assert not _journal(e, "VALUATION_RETARGET")


def test_once_the_list_is_read_the_holding_takes_its_valuation_target(tmp_path, readers, monkeypatch, known):
    """Not known is a delay, not a loss."""
    e = _engine(tmp_path); pos = _held(e)
    readers["levels"].series = _month_levels()
    readers["records"][pos.ticker] = _rec(base=130.0, ticker=pos.ticker)
    monkeypatch.setattr(ca, "_SHARE_LOG", {})
    e._valuation_pass({pos.ticker: 101.0}, _hist(100.0), datetime(2026, 10, 21, 5, 0))
    assert pos.target_price == 120.0
    known()
    e._valuation_pass({pos.ticker: 101.0}, _hist(100.0), datetime(2026, 10, 21, 5, 30))
    assert pos.target_price == 130.0 and pos.val_target["source"] == "retarget"


# ---- the list itself

def _nse(symbol, ex, subject):
    return {"symbol": symbol, "exDate": ex, "subject": subject, "isin": ""}


def test_the_list_is_one_call_of_two_years_and_keeps_only_share_actions():
    asked = []
    rows = [_nse("OLD", "02-Dec-2024", "Bonus 1:1"), _nse("TCS", "04-Jun-2026", "Bonus 1:1"), _nse("TCS", "05-Jun-2026", "Interim Dividend - Rs 11 Per Share"),
            _nse("X", "01-Jul-2026", "Rights 1:5 @ Premium Rs 10/-")]
    snap = ca.fetch_share_log(date(2026, 12, 23), get=lambda url: (asked.append(url), rows)[1])
    assert asked[0].endswith("&from_date=23-11-2024&to_date=22-01-2027")
    assert snap["from"] == "2024-11-23" and [(r["symbol"], r["kind"]) for r in snap["rows"]] == [("OLD", "bonus"), ("TCS", "bonus")]
    assert ca.SHARE_LOG_BACK_DAYS >= 730


@pytest.mark.parametrize("answer", [None, [], "blocked", [_nse("TCS", "05-Jun-2026", "Dividend - Rs 1 Per Share")]])
def test_an_answer_without_one_split_in_two_years_is_a_refusal(answer):
    assert ca.fetch_share_log(date(2026, 12, 23), get=lambda url: answer) is None
    # a cut list: its oldest split is months after the day it was asked from
    late, near = (_nse("TCS", day, "Bonus 1:1") for day in ("23-Jan-2025", "22-Jan-2025"))
    assert ca.fetch_share_log(date(2026, 12, 23), get=lambda url: [late]) is None
    assert ca.fetch_share_log(date(2026, 12, 23), get=lambda url: [near])["rows"]

    def boom(url):
        raise OSError("reset")
    assert ca.fetch_share_log(date(2026, 12, 23), get=boom) is None


def test_the_list_is_replaced_whole_and_never_by_an_older_one(monkeypatch):
    monkeypatch.setattr(ca, "_SHARE_LOG", {})
    assert ca.set_share_log(_log(BONUS, SPLIT, SPLIT, BONUS)) and ca.share_log_info()["rows"] == 4
    assert ca.set_share_log(_log(BONUS, day="2026-10-21")) is False                      # half the market's splits do not vanish
    assert ca.set_share_log(_log(SPLIT, SPLIT, day="2026-10-21")) and ca.share_log_info()["rows"] == 2
    assert ca.set_share_log(_log(BONUS, day="2026-10-01")) is False
    for junk in (None, {}, [], {"schema": 2}, {**_log(), "from": "x"}, {**_log(), "day": None}, {**_log(), "rows": None}):
        assert ca.set_share_log(junk) is False
    assert ca.share_log_info()["day"] == "2026-10-21"


def test_the_adjuster_never_reads_the_two_year_list(monkeypatch):
    """A split from last year must not reach a holding: the adjuster works from
    the day's window, the store and the committed file only."""
    monkeypatch.setattr(ca, "_SHARE_LOG", _log({**BONUS, "symbol": "ZZTEST"})); monkeypatch.setattr(ca, "_WINDOW", {})
    monkeypatch.setattr(ca, "_STORE_READER", None); monkeypatch.setattr(ca, "_FETCHED", {})
    assert ca.actions_for_many(["ZZTEST"]) == {"ZZTEST": []} and ca.actions_for("ZZTEST") == []


# ---- review of 23 Dec: a PEER's split must not move this stock's target

def _peer(t, end="2026-03-31"):
    return {"ticker": t, "method": "ev", "period_end": end, "basic_eps": 10.0, "shares_outstanding": 100.0, "ebitda": 1000.0,
            "revenue": 5000.0, "total_debt": 0.0, "cash": 0.0, "equity": 1000.0, "ebit": 500.0}


def test_a_peer_split_since_its_statements_has_a_price_and_no_multiple():
    from trading.valuation import pipeline as P
    asked = []

    def left_out(t, since):
        asked.append((t, since))
        return "Bonus 1:1 on 2026-06-04" if t == "B.NS" else ""
    a, b = P.peer_rows_from_base([_peer("A.NS"), _peer("B.NS")], {"A.NS": 100.0, "B.NS": 50.0}.get, left_out)["ev"]
    assert asked == [("A.NS", "2026-03-31"), ("B.NS", "2026-03-31")]
    assert a["ev_ebitda"] == 10.0 and a["pe"] == 10.0 and "left_out" not in a
    assert b["price"] == 50.0 and b["left_out"] and {b[k] for k in ("pe", "pb", "ev_ebitda", "ev_ebit", "ev_sales")} == {None}
    assert P.peer_rows_from_base([_peer("B.NS")], {"B.NS": 50.0}.get)["ev"][0]["pe"] == 5.0      # no list given: as before


def test_a_stake_filed_before_the_subsidiarys_split_is_not_priced(monkeypatch):
    from trading.valuation import pipeline as P
    monkeypatch.setattr(P, "_holdco_rows", lambda sym: [{"subsidiary": "AAA", "shares_held": 5, "asof": "2026-09-30"},
                                                        {"subsidiary": "BBB", "shares_held": 5, "asof": "2026-09-30"}])
    kw = P._range_inputs("sotp", {}, {}, {}, {}, [], {}, method="holding_sotp", sym="HOLD", price_of=lambda t: 100.0,
                         left_out=lambda t, since: "Split" if (t, since) == ("BBB.NS", "2026-09-30") else "")
    assert kw["subsidiary_prices"] == {"AAA": 100.0}
