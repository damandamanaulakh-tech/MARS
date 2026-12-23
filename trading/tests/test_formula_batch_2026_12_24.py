"""research/formula_batch_2026_12_24: the replay by hand, and its score, stop and target against the app's own."""
import io
import math
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from research.formula_batch_2026_12_24 import formula_tests as F
from trading import modes, quality, targets
from trading.config import Config
from trading.strategies.nifty200_momentum import momentum_score

ROOT = Path(__file__).resolve().parents[2]
M = "nifty200_momentum"


def bars(*rows, start="2026-01-05"):
    """Stock from (open, high, low, close) rows; 40 quiet days at 100 before them."""
    rows = [(100, 100, 100, 100)] * 40 + list(rows)
    df = pd.DataFrame([(*r, 1e6) for r in rows], columns=["Open", "High", "Low", "Close", "Volume"], index=pd.bdate_range(start, periods=len(rows)))
    return F.Stock(df)


def play(rows, x=None, lev=(.05, .20, 2.0), seg=M):
    y, why, n, _put = F.replay(bars(*rows), 39, 100.0, seg, lev, x)
    return round(y + F.COST, 4), why, n


def test_the_base_by_hand():
    up = (110, 112, 109, 111)
    assert play([(99, 101, 96, 98), (97, 98, 94, 97)]) == (-.05, "stop", 2)                   # touched in the day: at the stop
    assert play([(92, 99, 91, 98)]) == (-.08, "stop", 1)                                      # a gap: at the open
    assert play([(118, 121, 94, 120)]) == (-.05, "stop", 1)                                   # both touched: the stop first
    assert play([up, (119, 125, 118, 124)]) == (.20, "target", 2) and play([up, (130, 131, 129, 130)]) == (.30, "target", 2)
    assert play([(117, 119, 116, 118), (110, 111, 101, 108)]) == (round(119 * .85 / 100 - 1, 4), "trail", 2)     # 15% under yesterday's high
    _y, why, n = play([(100, 101, 99, 100)] * 200)
    d = pd.bdate_range("2026-01-05", periods=300)
    assert why == "close" and (d[39 + n] - d[39]).days >= 200 > (d[38 + n] - d[39]).days       # 200 calendar days
    assert play([up])[1] == "open"


def test_the_exit_rules_by_hand():
    up = lambda p: (p, p, p, p)                                                               # noqa: E731
    assert play([up(103), (101, 101, 97, 99)], dict(even_atr=1.0)) == (.0025, "stop", 2)       # up 1 x ATR (2): the stop is at cost
    assert play([up(101.5), (100, 101, 97, 99), (99, 99, 90, 91)], dict(even_atr=1.0))[0] == -.05
    assert play([up(110), up(120)], dict(parts=((.10, .5),))) == (.15, "target", 2)
    assert play([up(110), up(90)], dict(parts=((.10, .5),)))[0] == 0.0
    assert play([up(100 + 20 / 3), up(100 + 40 / 3), up(120)], dict(parts=((.2 / 3, 1 / 3), (.4 / 3, 1 / 3))))[0] == round((.2 + .4 / 3 + .2 / 3) / 3, 4)
    assert play([up(110), up(140), up(118)], dict(parts=((.10, .5),), no_target=True))[0] == round((.10 + .18) / 2, 4)
    assert play([up(101)] * 12, dict(slow=10)) == (.01, "close", 10) and play([up(106)] * 12, dict(slow=10))[1] == "open"
    assert play([(99, 99, 93, 96), up(120)], dict(on_close=True)) == (.20, "target", 2)        # dipped under and came back
    assert play([(99, 99, 93, 94)], dict(on_close=True)) == (-.06, "close", 1) and play([(99, 99, 89, 99)], dict(on_close=True))[0] == -.10
    assert play([up(121), up(130), up(110)], dict(run_on=True)) == (.10, "stop", 3)            # stop at 118, a gap to 110: the open
    assert play([up(116), (112, 112, 108, 109)], dict(lock=True)) == (.10, "stop", 2)          # +16%: ten locked
    assert play([up(108), up(120)], dict(adds=((.08, .5), (.16, .5)))) == (round((1.2 + .5 * 120 / 108 + .5) / 2 - 1, 4), "target", 2)
    y, why, _ = play([(99, 99, 97, 98), up(90)], dict(avg_down=True))
    half = .5 * 100 / 97.5
    assert why == "stop" and y == round((1 + half) * .90 / 1.5 - 1, 4)
    stop = (100 + half * 97.5 - 5) / (1 + half)                                                # the money at risk is the first ticket's 5%
    assert play([(99, 99, 97, 98), (98, 98, 90, 91)], dict(avg_down=True))[0] == pytest.approx(-.05 / 1.5, abs=1e-4) and stop > 95
    for low, close in ((95.5, 99), (90, 91)):                                                  # the same day falls on to the closer stop, whatever its close
        assert play([(99, 99, low, close), up(120)], dict(avg_down=True)) == (round(-.05 / 1.5, 4), "stop", 1)
    assert play([(92, 93, 91, 92)], dict(avg_down=True)) == (-.08, "stop", 1)                  # a gap under the stop buys nothing more
    assert play([up(101)] * 6, dict(days=5)) == (.01, "close", 5)
    ch = bars(*[up(100 + k) for k in range(1, 16)], (114, 114, 104, 105))
    want = max(ch.h[33:55]) - 3 * ch.atr22[54]
    assert F.replay(ch, 39, 100.0, M, (.05, .60, 2.0), dict(chandelier=True))[0] == pytest.approx(want / 100 - 1 - F.COST)


def test_supertrend_flips_and_obvious_stop():
    c = np.r_[np.linspace(100, 160, 60), np.linspace(159, 100, 40)]
    d = F.supertrend(c + 1, c - 1, c, 10, 3.0)
    assert np.isnan(d[9]) and d[59] == 1 and d[-1] == -1 and (np.diff(d[~np.isnan(d)]) != 0).sum() == 1
    s = bars((100, 100, 100, 100))
    s.l = s.l.copy(); s.l[38] = 95.3
    assert F.obvious_stop(s, 39, 100.0, .05) == pytest.approx(1 - 95.0 * .995 / 100)           # 95 is a round number: half a percent under it
    assert F.obvious_stop(s, 39, 100.0, .052) == pytest.approx(1 - 95.0 * .995 / 100) and F.obvious_stop(s, 39, 100.0, .07) == .07


def _real(name):
    with zipfile.ZipFile(ROOT / "data/history_upstox_export_2026-07-19.zip") as z:
        return pd.read_csv(io.BytesIO(z.read(name + ".csv")), parse_dates=["Date"], index_col="Date").sort_index()


@pytest.mark.parametrize("name", ["TCS.NS", "TATASTEEL.NS", "SAIL.NS"])
def test_score_stop_and_target_are_the_apps_own(name):
    df, cfg = _real(name), Config()
    s = F.Stock(df)
    assert {k: (v["stop"], v["target"], v["trail"], v["hold"]) for k, v in F.SEG.items()} == {
        k: (-p.stop_loss_pct, p.take_profit_pct, -p.trailing_stop_pct, p.max_hold_days) for k, p in modes.PRESETS.items() if k in F.SEG}
    for i in (400, 1500, 2600, len(df) - 1):
        cut = df.iloc[:i + 1]
        live = quality.blend_scores(momentum_score(cut.Close), quality.quality_score(cut.Close, cut.Volume), .35)
        assert s.score[i] == pytest.approx(live, abs=.02)
        px = float(cut.Close.iloc[-1])
        for seg, p in F.SEG.items():
            sd, td, a = F.levels(s, i, px, seg)
            assert td == pytest.approx(targets.target_pct_for(seg, px, cut, p["target"])[0]) and a == pytest.approx(targets.atr(cut))
            if p["atr_stop"]:
                assert sd == pytest.approx(min(max(.05, 2 * a / px), .15))


def test_nothing_reads_the_future():
    df = _real("TCS.NS")
    whole, cut = F.Stock(df), F.Stock(df.iloc[:2000])
    for k, a in whole.t.items():
        assert np.array_equal(a[:1995], cut.t[k][:1995], equal_nan=True), k
    assert whole.pullback(1990) == cut.pullback(1990)


def test_a_rule_that_helps_is_found_and_luck_is_not():
    rng = np.random.default_rng(1)
    n = 2400
    good = rng.random(n) < .5
    d = pd.DataFrame({"base": rng.normal(0, .08, n) + np.where(good, .03, -.03), "E98": good * 1.0, "E97": (rng.random(n) < .5) * 1.0,
                      "stop": .05, "slab": 1.5e5})
    d["X98"], d["X97"] = d.base + .01, d.base + rng.normal(0, .02, n)
    half, block = np.repeat(["first", "second"], n // 2), np.arange(n) // 100
    v = {k: F.verdict(F.judge(d, k, "base", half, block, 500)) for k in ("E98", "E97", "X98", "X97")}
    assert v["E98"] == "PASS, STRONG" and v["X98"] == "PASS" and "PASS" not in v["E97"] and "PASS" not in v["X97"]
    r = F.judge(d, "E98", "base", half, block, 10)[0]
    g = d[:1200]
    assert r["gain_pts"] == pytest.approx(100 * (g.base[g.E98 > 0].mean() - g.base.mean())) and r["refused_mean_pct"] == pytest.approx(100 * g.base[g.E98 == 0].mean())
    d["X12"], d["X12_put"] = np.where(good, .10, -.02), np.where(good, 1.0, 2.0)
    assert F.judge(d, "X12", "base", half, block, 10)[0]["kept_pct"] == pytest.approx(100 * (g.assign(y=d.X12, p=d.X12_put).eval("y * p").sum() / d.X12_put[:1200].sum()))
    d["E98"] = np.nan
    assert F.verdict(F.judge(d, "E98", "base", half, block, 10)) == "NO ANSWER" and math.isnan(F._agree(lambda n: 1.0, np.zeros(5), 5))


# ------------------------------------------------------------------ the owner's own trades
def _own():
    import sys
    sys.path.insert(0, str(ROOT / "research/formula_batch_2026_12_24"))
    import own_trades
    return own_trades


def test_the_trades_file_and_a_fill_from_before_a_split(tmp_path):
    from trading.paper import ClosedTrade, Portfolio
    from trading.reports import write_trades_csv
    O, cfg = _own(), Config()
    cfg.state_dir = str(tmp_path)
    p = Portfolio(cfg)
    say = [("MOM 70 + QUALITY 60 (blend 35%) = 66", "STOP_LOSS", []), ("OWNER BUY from scan", "OWNER_SELL", ["owner_pick"]), ("OCEAN: dip", "TAKE_PROFIT", ["ocean"]),
           ("Score 71.0/100. Top drivers: x", "SQUARE_OFF", []), ("Score 71.0/100. Top drivers: x", "MAX_HOLD", []), ("MOM 1", "CORPORATE_ACTION_RESTATED", [])]
    from datetime import datetime
    for why, reason, tags in say:
        p.trades.append(ClosedTrade(ticker="TCS.NS", qty=10, entry_price=100.0, exit_price=95.0, entry_date=datetime(2026, 11, 2, 18, 40), exit_date=datetime(2026, 11, 9, 4, 0),
                                    reason=reason, sector="IT", entry_score=66.0, reasoning=why, gross_pnl=-50.0, costs=2.0, net_pnl=-52.0, tags=tags))
    t, left = O.load(write_trades_csv(p))
    assert list(t.segment) == [M, M, "ocean", "intraday", ""] and left == {"restated for a split or bonus": 1}
    assert t.entry_date[0].date().isoformat() == "2026-11-03" and t.actual[0] == pytest.approx(-.052)      # 18:40 UTC is the next day in India
    s = bars((200, 210, 195, 205))
    assert O.on_basis(204.0, s, 40) == 204.0 and O.on_basis(1025.0, s, 40) == pytest.approx(205.0) and O.on_basis(330.0, s, 40) is None


def test_the_notebook_carries_these_very_programs():
    _own()
    import make_notebook
    c = ["".join(x["source"]) for x in make_notebook.build()["cells"]]
    for n, text in zip(("formula_tests.py", "own_trades.py"), c[1:3]):
        assert text == f"%%writefile {n}\n" + (ROOT / "research/formula_batch_2026_12_24" / n).read_text()
