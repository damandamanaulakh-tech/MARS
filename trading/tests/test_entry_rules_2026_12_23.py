"""Rows A20 / A21: the readings, the limits and the test a limit must pass."""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from trading import entry_rules as er

ROW = {"c": {"momentum": 71.5, "quality": 60.0}, "score": 67.4, "timing": True, "vol": {"tk": True, "tr": 1.31, "sk": False, "sr": 0.8}, "abs_mom": False,
       "structures": {"doji": True, "hammer": False, "urr": None}, "candle": "doji", "outcome": "cash",
       "multi": {"mom20": 0.042, "rank20": {"rank": 7, "of": 900}, "rows": {"ash08": {"score": 74.0}, "am07": {"score": 67.4}}}}


def test_the_readings_are_the_scans_own_numbers():
    assert er.readings(ROW) == {"score": 67.4, "timing": 1.0, "abs_mom": 0.0, "volume_trend": 1.31, "volume_spike": 0.8, "mom20": 4.2, "rank20": 7.0, "ash08": 74.0,
                                "part:momentum": 71.5, "part:quality": 60.0, "candle:doji": 1.0, "candle:hammer": 0.0}
    assert er.readings({}) == {} == er.readings(None)
    assert er.readings({"score": float("nan"), "vol": None, "multi": {"rank20": None, "rows": {"ash08": None}}, "c": {"x": "n/a"}}) == {}


def test_a_trades_own_buy_record_gives_its_score_and_parts():
    entry = {"components": {"momentum": 70, "quality": None}, "gates": {"score": {"value": 66.2}, "volume": {"value": 1.4}, "volume_spike": {"value": {"a": 1}}}}
    assert er.readings_of_buy(entry) == {"score": 66.2, "volume_trend": 1.4, "part:momentum": 70.0}
    assert er.readings_of_buy({"status": "unavailable"}) == {} == er.readings_of_buy(None)


@pytest.mark.parametrize("bad", [None, "x", {}, {"segment": "ocean", "param": "score", "min": 1}, {"segment": "swing", "param": "score"}, {"segment": "swing", "param": "shoe", "min": 1},
                                 {"segment": "swing", "param": "part:", "min": 1}, {"segment": "swing", "param": "score", "min": 80, "max": 70}, {"segment": "swing", "param": "score", "min": "abc"}])
def test_a_limit_that_says_nothing_is_no_limit(bad):
    assert er.clean_rule(bad) is None and er.refused_by([bad], "swing", {"score": 1.0}) is None


def test_a_limit_refuses_only_a_reading_outside_it_in_its_segment():
    q = {"segment": "swing", "param": "part:quality", "min": 50, "max": 80}
    for x, refused in ((49.9, True), (50, False), (80, False), (80.1, True)):
        assert bool(er.refused_by([q], "swing", {"part:quality": x})) is refused
    assert er.refused_by([q], "short", {"part:quality": 1.0}) is None and er.refused_by([q], "swing", {}) is None and er.refused_by(None, "swing", {}) is None
    none = {"segment": "swing", "param": "candle:doji", "max": 0}
    assert er.refused_by([q, none], "swing", {"part:quality": 60.0, "candle:doji": 1.0})["param"] == "candle:doji"


def test_the_lowest_score_is_the_segments_floor_and_is_not_checked_twice():
    band = {"segment": "swing", "param": "score", "min": 72, "max": 85}
    assert er.refused_by([band], "swing", {"score": 60.0}) is None and er.refused_by([band], "swing", {"score": 86.0})
    assert er.meets(band, {"score": 60.0}) is False


def test_the_words():
    say = lambda **k: er.words({"segment": "swing", "min": None, "max": None, **k})
    assert say(param="score", min=58) == "Score at least 58" and say(param="score", min=72, max=85) == "Score 72 to 85" and say(param="volume_spike", max=1.5) == "Latest volume against the 20 before at most 1.5"
    assert say(param="candle:evening_doji_star", max=0) == "Candle: evening doji star: no"
    assert er.label("part:vol_adj_upside") == "Month's gain for its volatility (score part)"
    # a stock that fails either is never bought, so no closed trade can judge a limit on them
    assert er.clean_rule({"segment": "swing", "param": "timing", "min": 1}) is None and er.clean_rule({"segment": "swing", "param": "abs_mom", "min": 1}) is None


def test_a_candle_limit_says_yes_or_no():
    """Second review: 'at most 1' was listed as 'no' and let every stock in."""
    rule = lambda **k: er.clean_rule({"segment": "swing", "param": "candle:doji", **k})
    assert (rule(min=1)["min"], rule(min=1)["max"]) == (1.0, None) == (rule(min="0.5", max=1)["min"], rule(min="0.5", max=1)["max"])
    assert (rule(max=0)["min"], rule(max=0)["max"]) == (None, 0.0) == (rule(min=0, max=0)["min"], rule(min=0, max=0)["max"])
    for says_nothing in ({"max": 1}, {"min": 0}, {"min": 0, "max": 1}, {"min": 0.2, "max": 0.8}, {"min": 5}, {"max": -1}):
        assert rule(**says_nothing) is None


def test_a_month_is_limited_in_percent_as_it_is_labelled():
    up40 = er.readings({"multi": {"mom20": 0.4}})
    assert up40 == {"mom20": 40.0} and er.refused_by([{"segment": "swing", "param": "mom20", "max": 10}], "swing", up40)


def test_the_floor_in_force_is_the_last_one_put_to_use():
    from types import SimpleNamespace as N
    cfg = N(mode="swing", min_score_to_enter=60.0, entry_rules=[])
    assert er.floor_of(cfg) == 60.0 and er.new_floor(cfg, "swing") is None
    cfg.entry_rules = [{"segment": "swing", "param": "score", "min": 70}, {"segment": "short", "param": "score", "min": 90}, {"segment": "swing", "param": "score", "min": 57}, {"segment": "swing", "param": "score", "max": 85}, "damaged"]
    assert er.floor_of(cfg) == 57.0 and len(er.rules_of(cfg, "swing")) == 3
    for damaged in (None, "x", 5, {"a": 1}):
        cfg.entry_rules = damaged
        assert er.floor_of(cfg) == 60.0
    assert er.floor_of(N()) == 0.0


# ------------------------------------------------------------------ the test --
def _book(n=400, per_day=4, edge=0, seed=1, params=1, **kw):
    rnd, rows = random.Random(seed), []
    for i in range(n):
        day = (date(2026, 1, 1) + timedelta(days=i // per_day)).isoformat()
        read = {f"part:p{k}": rnd.random() * 100 for k in range(params)}
        net = rnd.gauss(0, 5000) + (edge if read["part:p0"] >= 50 else -edge)
        rows.append({"day": day, "out": day, "net": net, "read": read, **kw})
    return rows


LOW = {"segment": "swing", "param": "part:p0", "min": 50, "max": None}


def _judge(rows, **kw):
    return er.judge_skip(rows, [er.meets(LOW, r["read"]) is False for r in rows], **kw)


def test_a_limit_that_helps_in_both_halves_passes():
    t = _judge(_book(edge=4000))
    assert t["passed"] and t["enough"] and [h["half"] for h in t["halves"]] == ["older", "newer"]
    old, new = t["halves"]
    assert old["n"] + new["n"] == 400 and old["days"] == new["days"] == 50 and old["saved"] == pytest.approx(-old["left_out"]["net"], abs=0.02) and old["beats"] > 0.99
    assert t["left_out"]["wins"] + t["left_out"]["losses"] == t["left_out"]["n"] and t["left_out"]["wins"] > 0      # winners left out are counted too


def test_a_limit_that_helps_in_one_half_only_does_not():
    rows = _book(edge=4000)
    for r in rows[200:]:
        r["net"] = -r["net"]
    t = _judge(rows)
    assert t["enough"] and not t["passed"] and t["halves"][0]["better"] and not t["halves"][1]["better"]


def test_leaving_trades_out_of_a_losing_book_is_not_enough():
    """Every trade loses, so leaving out any of them saves money: it must save more than
    as many trades picked at random."""
    rows = _book(edge=0, seed=3)
    for r in rows:
        r["net"] -= 20000
    t = _judge(rows)
    assert t["halves"][0]["saved"] > 0 and not t["passed"]


def test_leaving_small_winners_out_of_a_winning_book_saves_nothing():
    """The other way round: nearly all trades win. The limit leaves out the smallest
    winners, better than any random pick, and still costs money."""
    rows = _book(edge=0, seed=4)
    for i, r in enumerate(rows):
        r["net"] = 10.0 if not er.meets(LOW, r["read"]) else -20000.0 if i % 2 else 80000.0
    t = _judge(rows)
    assert t["enough"] and all(h["beats"] >= 0.9 and h["saved"] < 0 and not h["better"] for h in t["halves"]) and not t["passed"]


@pytest.mark.parametrize("cut", ["winners", "losers", "days"])
def test_too_few_trades_never_pass(cut):
    rows = _book(edge=4000) if cut != "days" else _book(n=300, per_day=5, edge=4000)      # 60 days: 30 in each half
    if cut != "days":
        keep = 25 if cut == "winners" else 0
        side = (lambda r: r["net"] > 0) if cut == "winners" else (lambda r: r["net"] < 0)
        for half in (rows[:200], rows[200:]):
            for r in [r for r in half if side(r)][keep or 25:]:
                r["net"] = 0.0
    t = _judge(rows)
    assert not t["enough"] and not t["passed"]


def test_a_trade_across_the_middle_is_in_neither_half():
    rows = _book()
    cut = er.halves(rows)[2]
    old = next(r for r in rows if r["day"] < cut)
    old["out"] = cut
    older, newer, _ = er.halves(rows)
    assert old not in older and old not in newer and len(older) + len(newer) == 399
    assert er.halves(rows[:3]) == ([], [], None)


def test_nothing_or_everything_left_out_says_nothing():
    rows = _book(n=40)
    assert er.beats_random(rows, [False] * 40) is None and er.beats_random(rows, [True] * 40) is None
    same = [{"net": -100.0} for _ in range(40)]
    assert er.beats_random(same, [True] * 5 + [False] * 35) == 0.5                      # no better than any other five


def test_stocks_added_must_make_money_in_both_halves():
    good = [{"day": r["day"], "out": r["out"], "net": r["net"] + 1500} for r in _book()]
    assert er.judge_added(good)["passed"]
    bad = [{**r, "net": r["net"] - (0 if i < 200 else 4000)} for i, r in enumerate(good)]
    t = er.judge_added(bad)
    assert t["enough"] and not t["passed"] and not er.judge_added(good[:50])["passed"] and not er.judge_added([])["passed"]


# ---------------------------------------------------------------- the search --
def test_the_evening_search_finds_a_real_limit_and_reads_the_older_half_only():
    rows = _book(edge=4000, params=12)
    got = er.search(rows, "swing")
    assert got["tested"] <= 3 and [x["rule"]["param"] for x in got["passed"]] == ["part:p0"] and got["passed"][0]["rule"]["segment"] == "swing"
    only_new = _book(edge=4000, params=12)
    for r in only_new[:200]:
        r["net"] = random.Random(r["day"] + str(r["net"])).gauss(0, 5000)
    assert not er.search(only_new, "swing")["passed"]                                    # an edge of the newer half alone is not searched for


def test_the_search_seldom_finds_anything_in_luck():
    found = sum(len(er.search(_book(edge=0, seed=s, params=50), "swing")["passed"]) for s in range(20))
    assert found <= 4


def test_a_yes_no_reading_is_tried_both_ways_and_a_rare_one_not_at_all():
    rows = [{"day": "d", "out": "d", "net": 1.0, "read": {"candle:doji": float(i % 2), "part:p0": float(i), "part:p1": 1.0}} for i in range(40)]
    assert [(c["param"], c["min"], c["max"]) for c in er.candidates(rows, "candle:doji")] == [("candle:doji", 1.0, None), ("candle:doji", None, 0.0)]
    assert len(er.candidates(rows, "part:p0")) == 8 and er.candidates(rows, "part:p1") == [] == er.candidates(rows[:19], "part:p0")


def test_trades_without_a_reading_cannot_make_a_limit_pass():
    """Review of 23 Dec: half the trades had the reading and lost a little more than the
    others; the search then 'found' a limit in 19 of 20 books of pure noise."""
    found = 0
    for seed in range(20):
        rows = _book(n=800, per_day=8, seed=seed)
        for i, r in enumerate(rows):
            r["net"] += 800 if i % 2 else -1000
            r["read"] = {**r["read"], "timing": 1.0} if i % 2 == 0 else {}
        got = er.search(rows, "swing")
        assert all(h["n"] <= 200 for x in got["passed"] for h in x["test"]["halves"])
        found += len(got["passed"])
    assert found <= 3 and got["tried"] == 8                                              # the timing gate reads the same for every buy: nothing to try


def test_luck_found_on_one_evening_seldom_survives_new_trades():
    """The same made-up books of pure luck, searched again and again as they grow."""
    suggested = passed = 0
    for seed in range(5):
        rows, finds = _book(n=1200, per_day=5, seed=200 + seed, params=14), []
        for days in range(85, 241, 15):
            day = rows[days * 5 - 1]["day"]
            _, finds = er.evening([r for r in rows if r["day"] <= day], "swing", finds, day)
            suggested += sum(f["since"] == day for f in finds)
            assert sum(f["state"] == "waiting" for f in finds) <= 3
            finds = [f for f in finds if f["state"] != "failed"]
        passed += sum(f["state"] == "passed" for f in finds)
    assert suggested >= 3 and passed <= 1


def test_a_find_is_judged_only_on_later_trades_with_the_reading():
    rows = _book(edge=4000)
    since = rows[199]["day"]
    t = er.judge_since(rows, LOW, since)
    assert t["state"] == "passed" and t["wins"] + t["losses"] == 200 and t["days"] == 50 and t["saved"] > 0
    assert er.judge_since(rows, LOW, rows[-1]["day"])["state"] == "waiting" == er.judge_since(rows[:300], LOW, since)["state"]
    for r in rows[200:]:
        r["net"] = -r["net"]
    assert er.judge_since(rows, LOW, since)["state"] == "failed"
    for r in rows[200:]:
        r["read"] = {}
    assert er.judge_since(rows, LOW, since)["days"] == 0


def test_a_segment_waits_for_three_finds_at_most():
    rows = _book(edge=4000, params=12)
    waiting = [{"rule": {"segment": "swing", "param": f"part:x{i}", "min": 1.0, "max": None}, "since": "2026-01-01", "state": "waiting"} for i in range(3)]
    assert len(er.evening(rows, "swing", waiting[:2], "2027-01-01")[1]) == 3 and len(er.evening(rows, "swing", waiting, "2027-01-01")[1]) == 3
    known = [{"rule": {**LOW, "min": 40.0}, "since": "2026-01-01", "state": "passed", "passed_on": "2026-06-01"}]
    assert er.evening(rows, "swing", known, "2027-01-01")[1] == known                            # the same end of the same reading is not found twice
    assert not er.same_side(LOW, {**LOW, "min": None, "max": 50}) and er.same_side(LOW, {**LOW, "max": 90})


def test_a_find_that_passed_stays_only_while_it_still_passes_a_run():
    """Third review: it stayed for ever, in green, after later trades had turned against it."""
    rows = _book(edge=4000)
    find = {"rule": LOW, "since": "2025-12-31", "state": "waiting"}
    _, (one,) = er.evening(rows, "swing", [find], "2026-06-01")
    assert (one["state"], one["passed_on"]) == ("passed", "2026-06-01")
    late = [{**r, "day": f"2027{r['day'][4:]}", "out": f"2027{r['out'][4:]}", "net": -r["net"]} for r in _book(n=400, edge=4000, seed=9)]
    (gone,) = er.evening(rows + late, "swing", [one], "2027-06-01")[1]
    assert (gone["state"], gone["why"], gone["since"]) == ("dropped", "run", "2025-12-31")
    against = [{**r, "net": -r["net"]} for r in rows[:60]]
    assert er.evening(against, "swing", [one], "2027-06-01")[1] == [one]                         # too few trades to say so: it stays
    # passed on the later trades, but a Run says no: never offered
    early = [{**r, "day": f"2025{r['day'][4:]}", "out": f"2025{r['out'][4:]}", "net": -r["net"]} for r in _book(n=400, edge=4000, seed=9)]
    gone = er.evening(early + rows, "swing", [find], "2026-06-01")[1][0]
    assert (gone["state"], gone["why"]) == ("dropped", "run") and gone["saved"] > 0
    again = {**find, "state": "dropped", "why": "later"}
    assert er.evening(early + rows, "swing", [again], "2026-06-02")[1][0] == again               # dropped once is dropped: it is not judged a second time


def test_a_dropped_find_leaves_its_end_free_the_same_evening():
    weak = {"rule": {**LOW, "min": 95.0}, "since": "2025-12-31", "state": "waiting"}
    rows = _book(edge=4000)
    gone, new = er.evening(rows, "swing", [weak], "2026-06-01")[1]
    assert (gone["state"], new["rule"]["min"], new["state"], new["since"]) == ("dropped", 43.81, "waiting", "2026-06-01")
    luck = _book(edge=0, seed=3)
    (gone,) = er.evening(luck, "swing", [weak], "2026-06-01")[1]
    assert (gone["state"], gone["why"]) == ("dropped", "later")                                                                     # kept: its trades still prove nothing
    assert er.evening(luck, "swing", [gone], "2026-06-02")[1] == [gone]


def test_a_small_saving_that_chance_could_make_does_not_prove_a_find():
    rows = _book(edge=300, seed=5)
    t = er.judge_since(rows, LOW, "2025-12-31")
    assert t["saved"] > 0 and er.beats_random(rows, [er.meets(LOW, r["read"]) is False for r in rows]) == pytest.approx(0.931) and t["state"] == "failed"


def test_a_find_in_use_stands_aside():
    """A tighter one can be found beside it, and it is not one of the three that wait."""
    rows = [r for r in _book(edge=4000) if r["read"]["part:p0"] >= 10]
    rest = [{"rule": {"segment": "swing", "param": p, "min": 10.0, "max": None}, "since": "2025-12-31", "state": s, "used": u} for p, s, u in
            (("part:p0", "passed", True), ("part:x", "waiting", True), ("part:y", "waiting", True), ("part:z", "waiting", False))]
    out = er.evening(rows, "swing", rest, "2026-12-23")[1]
    assert [f["state"] for f in out] == ["passed", "waiting", "waiting", "waiting", "waiting"] and out[4]["rule"]["param"] == "part:p0" and out[4]["rule"]["min"] > 10
    assert len(er.evening(rows, "swing", [{**f, "used": False} for f in rest[1:]], "2026-12-23")[1]) == 3


def test_too_few_trades_left_out_say_nothing_about_a_find():
    """Fourth review: a limit in use keeps away the very trades that could judge it, so
    after Undo it was dropped although nothing had turned against it."""
    rows = _book(edge=4000)
    few = [r for r in rows if r["read"]["part:p0"] >= 50 or r["day"] < "2026-01-04"]
    t = er.judge_since(few, LOW, "2025-12-31")
    assert t["wins"] >= 30 and t["losses"] >= 30 and t["days"] >= 40 and t["left_out"] == 9 and t["state"] == "waiting"
    after = rows + [{**r, "day": f"2027{r['day'][4:]}", "out": f"2027{r['out'][4:]}"} for r in _book(n=400, edge=4000, seed=9) if r["read"]["part:p0"] >= 50]
    assert not er.judge_skip([dict(r) for r in after], [er.meets(LOW, r["read"]) is False for r in after])["halves"][1]["better"]
    find = {"rule": LOW, "since": "2025-12-31", "state": "passed", "passed_on": "2026-06-01"}
    assert er.evening(after, "swing", [find], "2027-06-01")[1] == [find]


def test_a_find_hardly_any_trade_can_judge_gives_up_its_place_not_its_wait():
    """Fifth review: three finds on readings that went neutral filled the three places for
    ever. Seventh: dropped and found again, its clock went back to zero every time."""
    rows = _book(edge=4000, n=600)
    for r in rows:
        r["read"]["part:gone"] = 50.0
    finds = [{"rule": {**LOW, "param": "part:gone", "min": lo}, "since": "2025-12-31", "state": "waiting"} for lo in (43, 44, 45)]
    early = er.evening([r for r in rows if r["day"] < "2026-04-30"], "swing", finds, "2026-04-30")[1]                              # 119 buying days
    assert [f["state"] for f in early] == ["waiting"] * 3 and not any(f["slow"] for f in early)
    out = er.evening([r for r in rows if r["day"] <= "2026-04-30"], "swing", finds, "2026-04-30")[1]
    assert [(f["state"], f["slow"], f["since"]) for f in out[:3]] == [("waiting", True, "2025-12-31")] * 3 and out[3]["rule"]["param"] == "part:p0" and len(out) == 4
    # one that did leave out enough goes on waiting in its place, for the winners it still needs
    few = [{**r, "net": abs(r["net"]) if i < 20 else -abs(r["net"])} for i, r in enumerate(_book(n=150, per_day=1))]
    t = er.judge_since(few, LOW, "2025-12-31")
    assert t["left_out"] >= 10 and t["wins"] == 20 and t["days"] == 150 and t["state"] == "waiting" and not t["slow"]
    # a losing candle that stopped showing: the same limit is not suggested again beside the
    # slow one, whose clock goes on
    rnd, seen = random.Random(4), []
    for i in range(1320):
        day, there = (date(2026, 1, 1) + timedelta(days=i // 4)).isoformat(), i < 800 and rnd.random() < 0.3
        seen.append({"day": day, "out": day, "net": rnd.gauss(-6000 if there else 1500, 4000), "read": {"candle:doji": float(there)}})
    no = {"segment": "swing", "param": "candle:doji", "min": None, "max": 0.0}
    got, (one,) = er.evening(seen, "swing", [{"rule": no, "since": "2026-07-19", "state": "waiting"}], "2026-11-27")
    assert [x["rule"] for x in got["passed"]] == [no] and (one["since"], one["slow"], one["state"]) == ("2026-07-19", True, "waiting")
    assert er.evening(rows, "swing", [{**finds[0], "used": True}], "2026-06-01")[1][0] == {**finds[0], "used": True}             # at rest it is not judged


def test_the_new_ends_of_a_change():
    from trading.config import Config
    cfg = Config(mode="swing")
    cfg.apply_mode_preset()
    cfg.entry_rules = [{**LOW, "min": 30.0}]
    of = lambda *rules: [(e["param"], e["min"], e["max"]) for e in er.new_ends(list(rules), cfg)]
    assert of({**LOW, "min": 40, "max": 80}) == [("part:p0", 40, None), ("part:p0", None, 80)] and of({**LOW, "min": 30}) == [] == of({**LOW, "min": 20})
    score = lambda lo, hi=None: {"segment": "swing", "param": "score", "min": lo, "max": hi}
    assert of(score(57)) == [] == of(score(60)) and of(score(57, 85)) == [("score", None, 85)] and of(score(61)) == [("score", 61, None)]
    # what is shown, tested and stored: the new ends and a lower floor, nothing that holds already
    kept = lambda *rules: [(r["param"], r["min"], r["max"]) for r in er.what_changes(list(rules), cfg)]
    assert kept({**LOW, "min": 20, "max": 80}, score(57, 85)) == [("part:p0", None, 80), ("score", 57, 85)] and kept({**LOW, "min": 20}, score(60)) == [] and kept(score(60, 85)) == [("score", None, 85)]


def _score(lo, hi=None):
    return {"segment": "swing", "param": "score", "min": lo, "max": hi}


def test_a_lower_floor_ends_with_a_limit_it_was_tested_with():
    """Ninth review: 57 was tested on what 'quality at least 55' lets through; undoing the
    55 let in stocks no test ever saw."""
    of = lambda *names: [{**RULES[n], "id": n} for n in names]
    RULES = {"limit": {**LOW, "min": 55}, "floor": _score(57), "upper": _score(None, 85), "raised": _score(65), "both": _score(57, 90), "back": _score(62), "next": _score(58), "other": {**LOW, "segment": "short", "min": 55}}
    left = lambda rules, key: (lambda kept, ended: ([(r["id"], r["min"], r["max"]) for r in kept], [er.words(r) for r in ended]))(*er.without(rules, key, 60.0))
    assert left(of("limit", "floor"), "limit") == ([], ["Score at least 57"]) and left(of("upper", "floor"), "upper") == ([], ["Score at least 57"])
    assert left(of("limit", "both"), "limit") == ([("both", None, 90)], ["Score at least 57"])               # its upper end was tested on its own
    # put to use later, in another segment, or no lower than the floor before it: nothing else ends
    for rules in (("floor", "limit"), ("other", "floor"), ("limit", "raised"), ("raised", "floor")):
        assert left(of(*rules), "limit" if "limit" in rules else rules[0])[1] == []
    # tenth review: lowered from a raised floor, though not under the segment's own; and a raise of a floor that ends
    assert left(of("raised", "limit", "back"), "limit") == ([("raised", 65, None)], ["Score at least 62"])
    assert left(of("limit", "floor", "next"), "limit") == ([], ["Score at least 57", "Score at least 58"])
    assert left(of("floor", "limit", "next"), "limit") == ([("floor", 57, None), ("next", 58, None)], [])


def test_undo_lets_in_no_stock_that_no_test_saw():
    """400 plays of random uses and undos, judged stock by stock: a stock under the segment's
    own floor is bought only where one of the tests of that play had it among the added ones."""
    stocks = [(s, q) for s in range(50, 92) for q in (10, 45, 58)]
    floor = lambda rules: next((r["min"] for r in reversed(rules) if r["param"] == "score" and r["min"] is not None), 60)
    def bought(rules):
        low = floor(rules)
        return {(s, q) for s, q in stocks if s >= low and all(r["max"] is None or s <= r["max"] if r["param"] == "score" else q >= r["min"] for r in rules)}
    undone = ends = 0
    for play in range(400):
        rnd, rules, seen = random.Random(play), [], {x for x in stocks if x[0] >= 60}
        for step in range(30):
            if rules and rnd.random() < 0.5:
                rules, ended = er.without(rules, rnd.choice(rules)["id"], 60.0)
                undone, ends = undone + 1, ends + len(ended)
            else:
                limit, low = {**LOW, "min": rnd.choice((40, 55))}, _score(rnd.choice((52, 57, 58, 63, 65, 70)))
                rules = rules + [{**r, "id": str(step)} for r in rnd.choice(([limit], [low], [limit, low], [_score(rnd.choice((55, 62)), 90)], [_score(None, 85)]))]
                seen |= bought(rules)
            assert bought(rules) <= seen, (play, step, rules)
    assert undone > 3000 and ends > 300


def test_an_end_that_can_refuse_nothing_is_no_limit():
    """Eighth review: 'score 80 to 100' was held back for ever by an old find 'at most 70'."""
    of = lambda param, lo, hi: (lambda r: r and (r["min"], r["max"]))(er.clean_rule({"segment": "swing", "param": param, "min": lo, "max": hi}))
    assert of("score", 80, 100) == (80, None) and of("part:quality", 0, 50) == (None, 50) and of("ash08", 0, 100) is None and of("rank20", 1, 10) == (None, 10)
    assert of("volume_trend", 0, 3) == (None, 3) and of("mom20", 0, 100) == (0, 100) and of("candle:doji", 1, None) == (1, None) and of("candle:doji", None, 0) == (None, 0)


def test_what_is_in_force_is_the_floor_put_to_use_last():
    from trading.config import Config
    cfg = Config(mode="swing")
    cfg.apply_mode_preset()
    score = lambda lo, hi=None: {"segment": "swing", "param": "score", "min": lo, "max": hi}
    assert er.in_force(cfg) == [{"param": "score", "min": cfg.min_score_to_enter, "max": None}]
    done = lambda *rules: (setattr(cfg, "entry_rules", list(rules)), any(er.covers(r, score(71)) for r in er.in_force(cfg)))[1]
    assert not done(score(75), score(61)) and done(score(61), score(75)) and not done(score(75, 80), score(61)) and not done({**score(75), "segment": "short"})
    assert any(er.covers(r, score(None, 85)) for r in er.in_force(cfg)) is False
    cfg.entry_rules = [score(75, 80), score(61)]
    assert any(er.covers(r, score(None, 85)) for r in er.in_force(cfg))                          # the older limit's upper end still holds


def test_which_limit_does_the_work_of_which():
    at = lambda lo, hi: {"param": "part:p0", "min": lo, "max": hi}
    assert er.covers(at(50, None), at(40, None)) and er.covers(at(40, None), at(40, None)) and not er.covers(at(30, None), at(40, None))
    assert er.covers(at(None, 5), at(None, 9)) and not er.covers(at(None, 9), at(None, 5)) and not er.covers(at(50, None), at(None, 9)) and er.covers(at(50, 60), at(40, 70))
    assert not er.covers(at(50, None), at(40, 70)) and not er.covers({**at(50, None), "param": "score"}, at(40, None))


# ---------------------------------------------------------------- the scan --
def _scan_row(**kw):
    from trading import decision_evidence as de
    return {"ticker": "TCS.NS", "score": 71.23, "components": {"quality": 44.44}, "timing_pass": True, "volume_gates": {"gate1": {"ok": True, "ratio": 1.4}, "gate2": {"ok": False, "ratio": 0.7}},
            "multi": None, "decision": de.new("TCS.NS", "swing", "scan", datetime(2026, 12, 23, 4, 0)), **kw}


@pytest.fixture()
def eng(tmp_path):
    from trading.config import Config
    from trading.engine import TradingEngine
    from trading.paper import Portfolio
    cfg = Config(state_dir=str(tmp_path), mode="swing")
    cfg.apply_mode_preset()
    return TradingEngine(cfg, Portfolio.fresh(cfg))


def test_the_scan_asks_the_limits_in_use_on_the_readings_it_records(eng, monkeypatch):
    r = _scan_row()
    monkeypatch.setattr("trading.candles.scan_all_patterns", lambda *a, **k: 1 / 0)
    assert eng.cfg.entry_rules == [] and eng._entry_rule_refusing(r, True, None) is None and "new_strategy" not in r["decision"]["gates"]
    eng.cfg.entry_rules = [{"segment": "swing", "param": "part:quality", "min": 44.44, "max": None}]
    assert eng._entry_rule_refusing(r, True, None) is None and r["decision"]["gates"]["new_strategy"]["state"] == "passed"
    eng.cfg.entry_rules = [{"segment": "swing", "param": "part:quality", "min": 44.45, "max": None}]                              # not on the 44.4 a screen shows
    assert eng._entry_rule_refusing(r, True, None) and eng._row_readings(r, True, {})["c"] == {"quality": 44.4}
    eng.cfg.entry_rules = [{"segment": "swing", "param": "part:quality", "min": 50, "max": None}]
    assert eng._entry_rule_refusing(r, True, None)["param"] == "part:quality" and r["decision"]["gates"]["new_strategy"]["state"] == "failed"
    eng.cfg.entry_rules = [{"segment": "short", "param": "part:quality", "min": 50, "max": None}, "damaged"]
    assert eng._entry_rule_refusing(r, True, None) is None


def test_a_limit_that_could_not_be_read_is_not_recorded_as_passed(eng):
    r = _scan_row()
    eng.cfg.entry_rules = [{"segment": "swing", "param": "rank20", "max": 5}]
    assert eng._entry_rule_refusing(r, True, None) is None
    gate = r["decision"]["gates"]["new_strategy"]
    assert gate["state"] == "unavailable" and "20-session rank" in gate["reason"]


def test_candles_are_read_only_when_a_limit_names_one(eng, monkeypatch):
    calls = []
    monkeypatch.setattr("trading.candles.scan_all_patterns", lambda *a, **k: calls.append(1) or {"doji": True})
    frame = pd.DataFrame({"Close": [1.0]})
    eng.cfg.entry_rules = [{"segment": "swing", "param": "score", "max": 90}]
    assert eng._entry_rule_refusing(_scan_row(), True, frame) is None and not calls
    eng.cfg.entry_rules = [{"segment": "swing", "param": "candle:doji", "max": 0}]
    assert eng._entry_rule_refusing(_scan_row(), True, frame)["param"] == "candle:doji" and calls == [1]
    monkeypatch.setattr("trading.candles.scan_all_patterns", lambda *a, **k: 1 / 0)
    assert eng._entry_rule_refusing(_scan_row(), True, frame) is None                  # a fault refuses nothing
    monkeypatch.setattr(er, "readings", lambda row: 1 / 0)
    assert eng._entry_rule_refusing(_scan_row(), True, frame) is None


def test_a_real_scan_buys_by_the_limits_in_use_and_names_what_they_stop(tmp_path, monkeypatch):
    from trading.tests.test_multi_formula_gate import _engine
    e = _engine(tmp_path, monkeypatch, gate=False)
    e.scan()
    assert e.portfolio.last_scan_opened == ["UPP.NS"]
    read = e.pass_readings["rows"]["UPP.NS"]
    assert {"score", "timing", "abs_mom", "part:momentum", "part:quality", "volume_trend", "mom20"} <= set(read) and sum(k.startswith("candle:") for k in read) > 25
    for limit, opened in (({"param": "part:quality", "min": read["part:quality"] - 0.001}, ["UPP.NS"]), ({"param": "part:quality", "min": read["part:quality"] + 0.001}, []),
                          ({"param": "score", "max": read["score"] - 0.001}, []), ({"param": "score", "min": read["score"] + 0.001}, [])):
        e = _engine(tmp_path / str(limit), monkeypatch, gate=False)
        e.cfg.entry_rules = [{"segment": "nifty200_momentum", "min": None, "max": None, **limit}]
        e.portfolio.decision_journal.append({"ts": __import__("datetime").datetime.utcnow().isoformat(), "action": "NEW_STRATEGY_BLOCKED", "mode": "intraday", "tickers": [], "count": 0})
        e.scan()
        assert e.portfolio.last_scan_opened == opened
        if limit.get("min") and limit["param"] == "score":                          # a higher floor: below it, as below any floor
            assert not e.portfolio.last_scan_skipped and e.portfolio.scan_matrix["score_floor"] == limit["min"]
        elif not opened:
            assert e.portfolio.last_scan_skipped[0]["reason"].startswith("new_strategy: ")
            row = next(r for r in e.portfolio.scan_matrix["rows"] if r.get("t", r.get("ticker")) == "UPP.NS") if isinstance(e.portfolio.scan_matrix["rows"], list) else e.portfolio.scan_matrix["rows"]["UPP.NS"]
            assert e.portfolio.last_scan_skipped[0]["reason"] in row.values()                                        # whole, not cut before its number
            line = [x for x in e.portfolio.decision_journal if x.get("action") == "NEW_STRATEGY_BLOCKED" and x["mode"] != "intraday"]        # another segment's line of today stops none
            assert len(line) == 1 and line[0]["tickers"] == ["UPP.NS"] and line[0]["count"] == 1
            refused = [x for x in e.portfolio.decision_journal if x.get("action") == "SCAN_DECISION" and x["evidence"]["path"] == "scan"][0]["evidence"]
            assert refused["gates"]["new_strategy"]["state"] == "failed" and refused["outcome"] == "blocked"


def test_the_five_minute_line_counts_a_limited_stock_as_cleared(eng):
    """Twelfth review: '0 cleared the score' beside 'your limit: 1'."""
    from datetime import datetime
    from trading import decision_evidence as de
    now = datetime(2026, 12, 23, 5)
    decisions = {t: de.new(t, "intraday", "scan", now) for t in ("A.NS", "B.NS", "C.NS", "D.NS")}
    skipped = [{"ticker": "A.NS", "reason": "new_strategy: Score at most 1"}, {"ticker": "B.NS", "reason": "volume_spike"}, {"ticker": "C.NS", "reason": "already_held"}]
    eng._finish_side_pass(decisions, [{"ticker": t} for t in decisions], [{"ticker": "C.NS"}], [], skipped, now)
    line = eng.portfolio.decision_journal[-1]
    assert line["action"] == "INTRADAY_PASS" and line["cleared_score"] == 3 and "4 scored, 3 cleared the score" in line["why"]


def _scan_at(tmp_path, monkeypatch, name, own, rules, vol=1.0):
    """A real scan of the one strong stock with this floor in Settings and these limits in
    use; the size leaves its 5% cap so a change of it would show."""
    from trading.tests.test_multi_formula_gate import _engine
    e = _engine(tmp_path / name, monkeypatch, gate=False)
    e.cfg.min_score_to_enter, e.cfg.kelly_ic, e.cfg.entry_rules = own, 0.002, rules
    e.scan()
    return e


def _floor(x):
    return [{"segment": "nifty200_momentum", "param": "score", "min": float(x), "max": None}]


def test_a_new_floor_changes_which_stocks_are_bought_and_no_size(tmp_path, monkeypatch):
    """Review of 23 Dec: written into Settings, a floor of 58 for 62 also made every other
    buy 11% larger, which no test had counted."""
    cost = lambda e: sum(p.qty * p.entry_price for p in e.portfolio.positions.values())
    plain = _scan_at(tmp_path, monkeypatch, "plain", 62.0, [])
    assert 150_000 < cost(plain) < 0.049 * 5e7
    for x in (58, 66):
        e = _scan_at(tmp_path, monkeypatch, str(x), 62.0, _floor(x))
        assert cost(e) == cost(plain) and e.portfolio.scan_matrix["score_floor"] == x and e.cfg.min_score_to_enter == 62.0
    # let in by the new floor alone (score 98.2, own floor 99): the smallest size
    assert not _scan_at(tmp_path, monkeypatch, "under", 99.0, []).portfolio.positions
    low = _scan_at(tmp_path, monkeypatch, "low", 99.0, _floor(90))
    assert low.portfolio.last_scan_opened == ["UPP.NS"] and 150_000 <= cost(low) < 160_000
    buy = next(x for x in low.portfolio.decision_journal if x.get("action") == "BUY")
    assert buy["sizing"]["reason"] == "let_in_by_new_strategy_floor"


def test_the_size_of_a_stock_let_in_by_a_new_floor():
    from trading.config import Config
    from trading.sizing import position_notional_for
    close = pd.Series([100 + (i % 7) for i in range(300)], dtype=float)
    cfg = Config(mode="swing")
    cfg.apply_mode_preset()
    size = lambda score: position_notional_for(cfg, 5e7, score, close)[0]
    before = [size(s) for s in (56, 58, 60, 61, 75)]
    assert before[:3] == [0.0, 0.0, 0.0] and before[4] > before[3] >= 150_000
    cfg.entry_rules = [{"segment": "swing", "param": "score", "min": 57}]
    assert [size(s) for s in (56, 58, 60, 61, 75)] == [0.0, 150_000, 150_000, *before[3:]]
    cfg.mode = "short"
    assert size(58) == 0.0                                                               # another segment
    cfg.mode, cfg.sizing_mode = "swing", "fixed"
    assert size(58) == size(75) == cfg.position_notional(5e7)


def test_nothing_held_is_sold_for_a_stock_only_a_new_floor_let_in(tmp_path, monkeypatch):
    from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine
    for own, rules, held in ((62.0, [], False), (99.0, _floor(90), True)):
        e = _scan_engine(tmp_path / str(own), monkeypatch)
        e.cfg.min_score_to_enter, e.cfg.entry_rules, e.portfolio.cash = own, rules, 149_000.0
        e.scan()
        assert ("OLD.NS" in e.portfolio.positions) is held
        assert any(x.get("action") == "ROTATION_EXIT" for x in e.portfolio.decision_journal) is not held


def test_a_pass_hands_over_the_exact_readings_of_every_stock(tmp_path, monkeypatch):
    from trading.tests.test_audit_s4_s9_2026_10_02 import _scan_engine
    e = _scan_engine(tmp_path, monkeypatch)
    e.portfolio.cash = 5e7
    e.scan()
    kept = e.pass_readings
    assert (kept["segment"], kept["side"], kept["floor"], kept["out"]["UPP.NS"]) == ("nifty200_momentum", False, 62.0, "opened") and set(kept["rows"]) == set(e.portfolio.scan_matrix["rows"])
    shown = e.portfolio.scan_matrix["rows"]["UPP.NS"]
    assert round(kept["rows"]["UPP.NS"]["score"], 1) == shown["score"] != kept["rows"]["UPP.NS"]["score"]
    assert e.portfolio.positions["UPP.NS"].trade_evidence["entry"]["gates"]["score"]["value"] == pytest.approx(kept["rows"]["UPP.NS"]["score"], abs=1e-4)
    e.scan()                                                                             # now held: never a stock 'the score alone' refused
    assert e.pass_readings["out"]["UPP.NS"] == "held"
    monkeypatch.setattr(e, "_trading_allowed", lambda now=None: False)
    e.scan()
    assert e.pass_readings is None                                                       # a night pass buys nothing and says nothing
    e._keep_pass_readings([(None, True, {})], {}, (), (), datetime(2026, 12, 23, 4, 0))
    monkeypatch.setattr(e, "_trading_allowed", lambda now=None: True)
    e._keep_pass_readings([(None, True, {})], {}, (), (), datetime(2026, 12, 23, 4, 0))
    assert e.pass_readings is None                                                       # a fault costs the record only


def test_a_five_minute_pass_ranks_and_keeps_the_stocks_it_bought(tmp_path, monkeypatch):
    from trading.tests.test_intraday_pipeline_2026_11_26 import _side_ready
    e, _ = _side_ready(tmp_path, monkeypatch)
    assert e.scan(side_pass=True).opened == ["UPP.NS"]
    kept = e.pass_readings
    assert kept["side"] and kept["segment"] == "intraday" and list(kept["rows"]) == ["UPP.NS"] and kept["out"] == {"UPP.NS": "opened"}
    assert kept["rows"]["UPP.NS"]["timing"] == 1.0 and "rank20" in kept["rows"]["UPP.NS"] and any(k.startswith("candle:") for k in kept["rows"]["UPP.NS"])
    rank = kept["rows"]["UPP.NS"]["rank20"]
    # a limit on the rank holds in this pass too
    e, _ = _side_ready(tmp_path / "again", monkeypatch)
    e.cfg.entry_rules = [{"segment": "intraday", "param": "rank20", "min": rank + 1, "max": None}]
    assert e.scan(side_pass=True).opened == [] and e.pass_readings is None
