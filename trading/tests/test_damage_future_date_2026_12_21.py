"""Row S39 (XR-046), owner "OK" + 21 Dec "ship S39 after S31 once all 12
checks pass": a market-damage reading dated in the future is treated as not
fresh (unknown), never as today's reading, and the refusal says why.

Before, `internals.is_fresh` only bounded the age from above, so a negative
age (asof after today) passed: Ocean's damage rail R2 and the register's
FII-08/09 trusted a corrupt or wrongly dated store."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from trading import internals


def _reading(asof, q90=False):
    return {"asof": asof, "static_cluster": False, "q90_cluster": q90, "sample": 191}


def test_a_reading_dated_after_today_is_not_fresh():
    assert internals.is_fresh(_reading("2026-12-31"), today="2026-12-21") is False
    assert internals.freshness(_reading("2026-12-22"), today="2026-12-21") == "future"


@pytest.mark.parametrize("asof,want", [
    ("2026-12-21", "fresh"), ("2026-12-16", "fresh"), ("2026-12-15", "stale"),
    ("2026-12-22", "future"), ("not-a-date", "missing"), ("", "missing")])
def test_every_freshness_case(asof, want):
    assert internals.freshness(_reading(asof), today="2026-12-21") == want
    assert internals.is_fresh(_reading(asof), today="2026-12-21") is (want == "fresh")


def test_no_reading_is_missing():
    assert internals.freshness(None) == "missing" and internals.freshness({}) == "missing"


def test_an_india_dated_reading_is_never_refused_in_the_hours_the_dates_differ(monkeypatch):
    """Between 00:00 and 05:30 IST the UTC date is a day behind; a reading
    dated by today's India date is not 'in the future'."""
    ist_today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()

    class _Date(date):
        @classmethod
        def today(cls):
            return ist_today - timedelta(days=1)          # the UTC date, a day behind
    monkeypatch.setattr("datetime.date", _Date)
    assert internals.freshness(_reading(ist_today.isoformat())) == "fresh"
    assert internals.freshness(_reading((ist_today + timedelta(days=1)).isoformat())) == "future"


def _future(days=3):
    return (datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
            + timedelta(days=days)).isoformat()


def test_ocean_rail_r2_refuses_a_future_reading_and_says_why():
    import numpy as np
    import pandas as pd
    from trading import decision_evidence as de
    from trading.engines import ocean
    vix = pd.Series(np.full(200, 12.0), index=pd.bdate_range(end="2026-12-18", periods=200))
    decision = de.new("X.NS", "ocean", "entry")
    with de.capture(decision):
        ok, why = ocean.crash_guard_market(vix, _reading(_future()))
    assert ok is False and why == "damage_reading_dated_in_future"
    gate = decision["gates"]["ocean_damage"]
    assert gate["state"] == "unavailable" and "dated after today" in gate["reason"]
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date().isoformat()
    calm = de.new("X.NS", "ocean", "entry")
    with de.capture(calm):
        ok, why = ocean.crash_guard_market(vix, _reading(today))
    assert (ok, why) == (True, "ok")                   # a real, calm reading still passes
    assert calm["gates"]["ocean_damage"]["reason"] == ""
    stale = (datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
             - timedelta(days=30)).isoformat()
    assert ocean.crash_guard_market(vix, _reading(stale)) == (False, "damage_reading_missing_or_stale")


def test_the_register_ignores_a_future_reading_and_says_so():
    import trading.register_v4 as rv
    from trading.tests.test_internals import _mini_panel
    future = {"asof": _future(), "value": 0.9, "sample": 48,
              "static_cluster": True, "q90_cluster": True}
    note = rv.market_view(_mini_panel(), damage_store=future)["FII-08"].note
    assert "[canonical store" not in note                # the store's YES was not trusted
    assert "dated after today" in note and future["asof"] in note
    stale = dict(future, asof=(date.today() - timedelta(days=30)).isoformat())
    note = rv.market_view(_mini_panel(), damage_store=stale)["FII-08"].note
    assert "[page panel — no fresh canonical store]" in note   # the stale wording is unchanged
