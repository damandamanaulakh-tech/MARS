"""Shipment set 2, part 6 (owner, 24 Dec 2026): which score inputs earned, and past odds beside a pick. Rows P12 A5."""
import importlib.util
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from trading.config import Config
from trading.scoring import COMPOSITE_MODES, weights_for
from web import score_record as R
from web.tests.test_trade_report_2026_12_24 import book, owner  # noqa: F401

ROOT = Path(R.__file__).resolve().parents[1]


def study():
    spec = importlib.util.spec_from_file_location("score_inputs_run", R.FOLDER / "run.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# ---------------------------------------------------------------- the study --
def made_up(gain, days=240, stocks=20, tie=False):
    """Readings where the input x is worth `gain` in the next 63 sessions, and y nothing."""
    rng, rows = np.random.default_rng(3), []
    for n, d in enumerate(pd.bdate_range("2018-01-01", periods=days, freq="5B")):
        x = rng.permutation(stocks).astype(float) * 5
        if tie:
            x = np.where(x >= 50, 100.0, 0.0)                                       # half the stocks share the top value
        for s in range(stocks):
            r = gain * x[s] / 100 + rng.normal(0, .02)
            rows.append({"ticker": f"S{s}", "day": d, "score": x[s], "momentum": x[s], "quality": 100 - x[s], "above200": True, "f21": r, "f63": r, "f126": r, "f252": r,
                         **{k: rng.random() * 100 for k in ("momentum_1m", "volume_expansion", "relative_strength", "vol_adj_upside", "breakout_quality", "sector_alignment")}})
    return pd.DataFrame(rows)


def test_the_study_finds_what_is_there_and_nothing_else(tmp_path, monkeypatch):
    m = study()
    monkeypatch.setattr(m, "HERE", tmp_path)
    m.judge(made_up(.10))
    got = json.loads((tmp_path / "result.json").read_text())["inputs"]
    # the top fifth holds x 80 to 95, the bottom 0 to 15: 80 points of x, 8% of return
    assert got["momentum"]["verdict"] == "earned" and got["momentum"]["before"] == pytest.approx(8, abs=.5) and got["momentum"]["after"] == pytest.approx(8, abs=.5)
    assert got["quality"]["verdict"] == "against" and got["quality"]["before"] == pytest.approx(-8, abs=.5)
    assert [got[k]["verdict"] for k in ("momentum_1m", "volume_expansion", "vol_adj_upside")] == ["none"] * 3


def test_equal_values_count_by_their_share_and_no_day_is_dropped(tmp_path, monkeypatch):
    """Half the stocks at 100, half at 0: each fifth is drawn from its half, on every day."""
    m = study()
    monkeypatch.setattr(m, "HERE", tmp_path)
    o = made_up(.10, tie=True)
    m.judge(o)
    got = json.loads((tmp_path / "result.json").read_text())["inputs"]["momentum"]
    assert got["days"] == o.day.nunique() and got["before"] == pytest.approx(10, abs=.5) and got["after"] == pytest.approx(10, abs=.5)


def test_the_stored_result_is_the_one_the_page_reads():
    r = R.record()
    assert r["stocks"] == 191 and set(r["inputs"]) == {"score", *R.NAMES} and r["from"] < "2015-08" and r["to"] > "2026-03"
    for v in r["inputs"].values():
        want = "earned" if min(v["before"], v["after"]) > 0 and v["t"] >= 2 else "against" if max(v["before"], v["after"]) < 0 and v["t"] <= -2 else "none"
        assert v["verdict"] == want
    assert {b["from"]: b["to"] for b in r["bands"]} == {0: 62, 62: 70, 70: 80, 80: 101}


# ---------------------------------------------------------------- P12: MARS Den --
def test_every_input_of_every_segment_is_listed_with_its_live_weight():
    cfg = Config()
    got = R.inputs(cfg)
    names = {**R.NAMES, **R.NO_PAST}
    used = {k for m in COMPOSITE_MODES for k, w in weights_for(m).items() if w > 0}
    assert used <= set(names)                                                       # a new input of a score needs a line here
    assert not any("Intraday" in dict(x["weights"]) for x in got["rows"] + got["no_past"])                      # its bars are 5 minutes long
    for m in set(COMPOSITE_MODES) - {"intraday"}:
        label = R.cb.LABELS.get(m, m)
        shown = {x["name"]: dict(x["weights"]).get(label) for x in got["rows"] + got["no_past"]}
        assert all(shown[names[k]] == (w or None) for k, w in weights_for(m).items() if k in names)
    momentum = {x["name"]: dict(x["weights"]) for x in got["rows"]}
    assert momentum[R.NAMES["quality"]] == {"Momentum": .35} and momentum[R.NAMES["momentum"]]["Momentum"] == pytest.approx(.65)
    cfg.quality_blend_pct = 0.0
    assert dict(R.inputs(cfg)["rows"][0]["weights"])["Momentum"] == 1.0


def test_mars_den_shows_it(owner, monkeypatch):  # noqa: F811
    html = owner.get("/den").text
    assert "data-score-record" in html and html.count("data-score-record-row") == 8 and "no past to test" in html and "Read quality with care" in html and "5-minute bars, so this record" in html
    words = lambda name: " ".join(re.sub("<[^>]+>", " ", html[html.index(">" + name):].split("</tr>")[0][1:]).split())                                    # noqa: E731
    assert words(R.NAMES["momentum"]) == "6 and 12-month return over volatility Momentum 65% +2.4 +2.6 earned"
    assert words(R.NAMES["quality"]).endswith("Momentum 35% -2.8 -2.6 did the opposite") and words("Its sector") .endswith("Short 5%, Swing 10%, Positional 5% +1.6 +0.7 earned")
    monkeypatch.setattr(R, "record", lambda: 1 / 0)
    html = owner.get("/den").text
    assert "den_weights_marker" in html and "data-score-record" not in html         # a missing file costs the table only


# ---------------------------------------------------------------- A5: odds and signals --
def test_the_odds_of_a_score():
    assert R.odds(75, True)["band"] == "70 to 80" and R.odds(62, True)["band"] == R.odds(61.96, True)["band"] == "62 to 70" and R.odds(61.94, True)["band"] == "under 62" and R.odds(100, True)["band"] == "80 and over"
    assert R.odds(75, False) is None and R.odds(None, True) is None and R.odds(75, None) is None               # 477 cases below the average: too few
    raw = next(b for b in R.record()["bands"] if b["from"] == 80 and b["above200"])
    got = R.odds(85, True)
    assert [a["months"] for a in got["ahead"]] == [1, 3, 6, 12] and got["ahead"][1]["up"] == raw["ahead"]["63"]["up"] and got["ahead"][3]["up_all"] == raw["ahead"]["252"]["up_all"]
    assert [b["band"] for b in R.bands()] == ["under 62", "62 to 70", "70 to 80", "80 and over"] and all(b["above200"] for b in R.bands())


def test_the_momentum_score_is_momentums_own():
    """After every rotation the matrix holds Positional's scores; Momentum's list keeps its own."""
    p = SimpleNamespace(scan_matrix={"mode": "positional", "rows": {"A.NS": {"score": 82.0}}}, momentum_shortlist={"mode": "nifty200_momentum", "ts": "t", "rows": {"A.NS": {"score": 71.2}}})
    assert R.momentum_score(p, "A.NS") == {"score": 71.2, "at": "t"} and R.momentum_score(p, "B.NS") is None
    p.scan_matrix = {"mode": "nifty200_momentum", "ts": "now", "rows": {"A.NS": {"score": 60.0}}}
    assert R.momentum_score(p, "A.NS") == {"score": 60.0, "at": "now"}
    for bad in (None, {}, {"mode": "nifty200_momentum"}, {"mode": "nifty200_momentum", "rows": {"A.NS": None}}, {"mode": "nifty200_momentum", "rows": {"A.NS": {"score": None}}}):
        assert R.momentum_score(SimpleNamespace(scan_matrix=bad, momentum_shortlist=None), "A.NS") is None


TODAY = (datetime.utcnow() + timedelta(hours=5, minutes=30)).date()


def watch(**rows):
    return SimpleNamespace(trigger_watch={"rows": {t + ".NS": r for t, r in rows.items()}})


def test_the_signals_with_a_record_are_named_strongest_first(caplog):
    day = (TODAY - timedelta(days=7)).isoformat()
    p = watch(A={"asof": day, "fired": ["T12W_0050", "T12W_0091", "T12W_0060", "NOPE"]}, B={"asof": day, "fired": ["T12W_0060"]}, C="damaged", D={"asof": day, "fired": 7},
              E={"asof": (TODAY - timedelta(days=8)).isoformat(), "fired": ["T12W_0091"]}, F={"fired": ["T12W_0091"]}, G={"asof": day, "fired": []})
    got = R.signals(p, "A.NS")
    assert got["fired"] == 4 and [x["id"] for x in got["rows"]] == ["T12W_0091", "T12W_0050"] and got["rows"][0]["hit"] == 9.35 and got["rows"][0]["usual"] == 3.45
    assert R.signals(p, "B.NS")["rows"] == [] and R.signals(p, "G.NS")["fired"] == 0
    assert all("did not look at" in R.signals(p, t)["why"] for t in ("C.NS", "X.NS")) and "did not look at" in R.signals(SimpleNamespace(trigger_watch=None), "A.NS")["why"]
    assert (TODAY - timedelta(days=8)).isoformat() in R.signals(p, "E.NS")["why"] and "unknown day" in R.signals(p, "F.NS")["why"]
    got = R.signals_of(p, ["D.NS", "A.NS", "B.NS", "X.NS", "C.NS", "E.NS", "F.NS"])                             # a damaged record costs its own line only
    assert [r.getMessage() for r in caplog.records] == ["signal beside D.NS"]
    assert {t: (x["id"], x["asof"]) for t, x in got.items()} == {"A.NS": ("T12W_0091", day)}


def test_only_signals_better_than_chance_and_with_the_figures_of_their_own_run():
    from trading.triggers import CALIBRATION
    known = R._signals()
    assert set(known) == {k for k, v in CALIBRATION.items() if v["proof_tag"] in ("VERIFIED", "SUPPORTED")}
    for k, x in known.items():
        assert x["times"] == pytest.approx(CALIBRATION[k]["lift"], abs=.02) and x["hit"] > x["usual"] and x["what"]
    assert known["T12W_0040"]["hit"] == 4.46                                        # measured again after its constant changed


def test_the_stock_page_and_the_scan_page(owner, monkeypatch):  # noqa: F811
    from web import state
    from web.tests.test_risk_sheet_2026_12_24 import frame
    df = frame(np.linspace(100, 200, 300))
    p = state.portfolio()
    monkeypatch.setattr("web.candle_chart.load_ohlcv", lambda t, tail=0: df)
    others = {f"S{n}.NS": {"score": 40.0 + n} for n in range(20)}                   # a standing needs 20 scored stocks
    monkeypatch.setattr(p, "scan_matrix", {"mode": "nifty200_momentum", "rows": {"TCS.NS": {"score": 85.0, "c": {"momentum": 90.0, "quality": 70.0}}, **others}})
    monkeypatch.setattr(p, "trigger_watch", {"rows": {"TCS.NS": {"asof": TODAY.isoformat(), "fired": ["T12W_0079", "T12W_0060"]}}})
    monkeypatch.setattr(p, "last_scan_picks", [{"ticker": "TCS.NS", "score": 85.0, "last_close": 200.0}, {"ticker": "INFY.NS", "score": 70.0, "last_close": 100.0}])
    html = owner.get("/chart/TCS.NS/checks").text
    assert "data-checks-odds" in html and "80 and over" in html and "60 of 100 were higher after 3 months (all stocks 58)" in html and "29 of 100 fell 10% or more (usually 19)" in html and "2 fired, 1 of them better than chance" in html and "Momentum score like its 85.0" in html
    row = lambda html: " ".join(re.sub("<[^>]+>", " ", html[html.index("80 and over"):].split("</tr>")[0]).split())                                      # noqa: E731
    html = owner.get("/scan").text
    assert row(html) == "80 and over 57 (55) 60 (58) 62 (60) 61 (60)" and "this table is not about their scores" not in html
    assert html.count("data-pick-signal") == 1 and "Signal: 29 of 100 fell 10% or more (usually 19)" in html and f"on {TODAY.isoformat()}." in html
    assert "did not look at this stock" in owner.get("/chart/INFY.NS/checks").text
    monkeypatch.setattr(p, "scan_matrix", {"mode": "swing", "rows": {"TCS.NS": {"score": 85.0}, **others}})
    html = owner.get("/chart/TCS.NS/checks").text
    assert "data-checks-standing" in html and "data-checks-odds" not in html        # the record is of the Momentum score only
    assert "The picks on this page are Swing's: this table is not about their scores." in owner.get("/scan").text
    monkeypatch.setattr(p, "momentum_shortlist", {"mode": "nifty200_momentum", "ts": "t", "rows": {"TCS.NS": {"score": 71.2}}})
    html = owner.get("/chart/TCS.NS/checks").text
    assert "Score 85.0" in html and "Momentum score like its 71.2" in html and "70 to 80" in html
    monkeypatch.setattr(R, "record", lambda: 1 / 0)
    r = owner.get("/scan")
    assert r.status_code == 200 and "data-scan-odds" not in r.text


def test_no_score_buy_sale_or_size_reads_it():
    readers = {str(f.relative_to(ROOT)) for d in ("trading", "web") for f in (ROOT / d).rglob("*.py") if "tests" not in f.parts and "score_record" in f.read_text()}
    assert readers == {"web/routes/den_routes.py", "web/routes/scan_routes.py", "web/stock_checks.py"}               # three pages, nothing else
