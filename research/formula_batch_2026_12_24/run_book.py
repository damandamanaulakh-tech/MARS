"""PLAN.md part 2. usage: python run_book.py <out folder>   (12 replays, 4 at a time, about 12 minutes)"""
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]


def one(job):
    arm, (wname, start, end, half) = job
    import stop_cooldown_study as S
    from exit_variant_study import load_history, make_cfg
    bt = S.bt

    class Close(S.Harness):
        def check_exit(self, pos, price, score, cfg, now, history=None):
            bar = history.iloc[-1]
            o, lo, hi = float(bar["Open"]), float(bar["Low"]), float(bar["High"])
            entry_day = pos.entry_date.date() == history.index[-1].date()
            sp, tp, entry = float(pos.stop_price or 0), float(pos.target_price or 0), float(pos.entry_price)
            hard = entry - 2 * (entry - sp)
            if sp > 0 and lo <= hard:
                self.fill[pos.ticker] = hard if (entry_day or o > hard) else o
                return True, "STOP_LOSS"
            if tp > 0 and hi >= tp:
                self.fill[pos.ticker] = tp if (entry_day or o < tp) else o
                return True, "TAKE_PROFIT"
            return self._orig[0](pos, price, score, cfg, now, history=history)      # the close against the stop

    hist = load_history()
    names = sorted(t for t in hist if t != "^NSEI")
    cfg = make_cfg(names, -0.05, 0.20, -0.15)
    cfg.state_dir = f"/tmp/fx_book_{arm}_{wname}"
    cfg.apply_mode_preset()
    cfg.backtest_cost_model = "legacy_delivery"                 # the study of October used these costs; the dated ones start in October 2024
    with (Close if arm == "close" else S.Harness)({"atr_k": 2.0, "cooldown": 0}, hist["^NSEI"].index):
        r = bt.run_backtest(cfg, start, end, universe=names, preloaded_history=hist)
    why = {}
    for t in r.trades:
        why[t["reason"]] = why.get(t["reason"], 0) + 1
    return dict(arm=arm, window=wname, half=half, return_pct=round(r.total_return_pct, 2), max_dd_pct=round(r.max_drawdown_pct, 2), trades=r.num_trades,
                win_rate_pct=round(r.win_rate_pct, 1), net_pnl=round(sum(t["net_pnl"] for t in r.trades)), exits=why)


if __name__ == "__main__":
    import stop_cooldown_study as S
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(4) as ex:
        rows = []
        for r in ex.map(one, [(a, w) for w in S.WINDOWS for a in ("live", "close")]):
            rows.append(r)
            print(r, flush=True)
            json.dump(rows, open(out / "book.json", "w"), indent=1)
