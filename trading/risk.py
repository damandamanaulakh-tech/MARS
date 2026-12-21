"""Pre-trade risk gates. Every entry must pass `can_open()` or it's blocked."""

from __future__ import annotations

import math
from dataclasses import dataclass

from .config import Config
from . import decision_evidence as de


@dataclass
class RiskState:
    cfg: Config
    starting_capital: float
    day_start_equity: float = 0.0
    kill_switch: bool = False

    def __post_init__(self) -> None:
        self.day_start_equity = self.starting_capital

    def roll_day(self, current_equity: float) -> None:
        self.day_start_equity = current_equity
        self.kill_switch = False

    def daily_pnl_pct(self, current_equity: float) -> float:
        if self.day_start_equity <= 0:
            return 0.0
        return (current_equity - self.day_start_equity) / self.day_start_equity

    def check_kill_switch(self, current_equity: float) -> bool:
        """Trip the kill switch if today's loss breaches threshold.

        With cfg.daily_kill_switch_enabled False (owner order, row S10 part 1)
        the switch never latches and a latch already held is released, so it
        neither sells the book nor stops a buy."""
        if not kill_switch_enabled(self.cfg):
            self.kill_switch = False
            return False
        if self.daily_pnl_pct(current_equity) <= self.cfg.daily_loss_halt_pct:
            self.kill_switch = True
        return self.kill_switch


def kill_switch_enabled(cfg) -> bool:
    """Is the daily -2% rule switched on? (row S10 part 1). A config with no
    such field keeps the old behaviour (on)."""
    return bool(getattr(cfg, "daily_kill_switch_enabled", True))


def min_trade_value(cfg: Config, target: float | None = None) -> float:
    """The smallest trade a scan may open (owner order 2026-10-04: Rs 1.5
    lakh, "no 25 k is needed"). Never above the trade's own target size, so
    a mode whose whole ticket is smaller (the legacy fixed Rs 1,25,000)
    still opens its own size instead of being refused outright."""
    floor = float(getattr(cfg, "min_position_value", 0) or 0)
    if target is not None and target > 0:
        floor = min(floor, float(target))
    return max(0.0, floor)


# XR-052's read-only pre-check, blocked_regardless_of_cash (27 Nov), was
# removed on 2026-12-03 (owner order 2026-12-02, table row S11). In production
# it could catch only the kill switch - it priced every pick at Rs 1, counted
# every holding as sold and judged the flat ticket - and a control that cannot
# fire must not stay looking live (R-10 / F-009). Rotation now rehearses the
# opening loop itself: engine._simulate_opens / engine._plan_entry.

def can_open(
    risk: RiskState,
    cash: float,
    current_equity: float,
    open_positions: dict,
    ticker: str,
    fill_price: float,
    cfg: Config,
    notional_override: float | None = None,
    category: str | None = None,
    *, when=None, include_entry_fees: bool = True,
    proposed_stop_price: float | None = None,
) -> tuple[bool, str, int]:
    """Decide whether a new position can open. Returns (ok, reason, qty).

    `notional_override` is the per-stock rupee size the caller computed (½-Kelly,
    owner order 2026-07-30). It replaces the flat per-trade size but is still
    subject to EVERY gate below — cash, reserve, sector count, sector capital,
    portfolio heat, min position value. Sizing got smarter; nothing got looser.

    `category` is the trade category the entry opens under (owner order
    2026-10-04, "fix it so all 5 categories get cash"): its share of the
    deployable capital is one more ceiling on the headroom. None (the
    default, and Ocean) = no category budget, the pre-2026-10-04 gate."""
    # Compute the stop before sizing and reuse it at booking. A wider ATR
    # stop must never consume only the category floor's risk budget.
    if proposed_stop_price is not None:
        try:
            proposed_stop_price = float(proposed_stop_price)
            valid_stop = (math.isfinite(proposed_stop_price) and
                          0 < proposed_stop_price < fill_price)
        except (ValueError, TypeError):
            valid_stop = False
        de.record("initial_stop", proposed_stop_price, {"above": 0, "below": fill_price},
                  passed=valid_stop, role="sizing")
        if not valid_stop:
            return False, "invalid_proposed_stop", 0
    _killed = bool(risk.kill_switch) and kill_switch_enabled(cfg)
    de.record("kill_switch", _killed, False, passed=not _killed)
    if _killed:
        return False, "kill_switch_active", 0

    # OWNER ORDER 2026-12-02 (row Z14): no open-positions ceiling any more;
    # the 222 gate ("max_positions_reached") is gone. Money decides below.

    # Reserve cap on deployed capital. AUDIT FIX A9 (2026-08-09): measured
    # against CURRENT EQUITY, not the frozen starting_capital — the old base
    # froze the book at Rs 50L forever (couldn't deploy growth) and, worse,
    # did NOT shrink the correction/panic reserve after losses. Falls back to
    # starting_capital only when the caller passes no equity.
    base_capital = current_equity if current_equity and current_equity > 0 \
        else cfg.starting_capital
    deployed = sum(p.qty * p.entry_price for p in open_positions.values())
    deploy_cap = base_capital * (1 - cfg.cash_reserve_pct)
    # OWNER ORDER 2026-12-02 - the Ocean reserve (cfg.ocean_reserve_pct;
    # trading/category_budget.ocean_pool). With a reserve set: Ocean entries
    # are bounded by the pool (Ocean's own cost against it) and cash, not by
    # the regime reserve, so the dip engine has its money in a correction or
    # a panic; every other entry is bounded by equity x (1 - regime reserve
    # - Ocean reserve) on its own cost, and may not spend the cash the pool
    # has not used yet. Reserve 0 (the default) = exactly the gate before.
    from . import category_budget as _cb
    ocean_frac = _cb.ocean_reserve_fraction(cfg)
    usable_cash = cash
    if ocean_frac > 0:
        ocean_cost = _cb.used(open_positions.values(), _cb.OCEAN)
        pool = _cb.ocean_pool(cfg, base_capital)
        if category == _cb.OCEAN:
            deployed = ocean_cost
            deploy_cap = pool
            de.record("ocean_reserve", deployed, deploy_cap,
                      passed=deployed < deploy_cap,
                      reason=f"Ocean reserve {ocean_frac:.2%} of {base_capital}")
            if deployed >= deploy_cap:
                return False, "ocean_reserve_full", 0
        else:
            deployed = deployed - ocean_cost
            deploy_cap = base_capital * (1 - cfg.cash_reserve_pct - ocean_frac)
            usable_cash = max(0.0, cash - max(0.0, pool - ocean_cost))
    de.record("reserve", deployed, deploy_cap, passed=deployed < deploy_cap,
              reason=f"Current equity base {base_capital}; reserve fraction {cfg.cash_reserve_pct}; Ocean reserve {ocean_frac}")
    if deployed >= deploy_cap:
        return False, "reserve_breached", 0

    # Per-trade size: caller-computed (½-Kelly) if supplied, else the owner's
    # fixed Rs value, else the pct fallback.
    de.record("estimated_edge", notional_override, 0,
              state="skipped" if notional_override is None else None,
              passed=notional_override is not None and notional_override > 0,
              reason="Fixed size" if notional_override is None else "Caller sizing notional")
    if notional_override is not None:
        if notional_override <= 0:
            return False, "no_estimated_edge", 0
        per_stock_cap = float(notional_override)
    else:
        per_stock_cap = cfg.position_notional()
    headroom = min(per_stock_cap, deploy_cap - deployed, usable_cash)

    # OWNER ORDER 2026-10-04: per-category cash budget (trading/
    # category_budget.py). A remainder under the slab is a FULL budget, never
    # a dust trade — the same floor the IFR throttle respects.
    # The money that may not be exceeded, whatever the rounding below does.
    hard_room = min(deploy_cap - deployed, usable_cash)
    if category is not None:
        from . import category_budget as cb
        left = cb.room(cfg, open_positions, category, base_capital)
        de.record("category_budget", left, max(cb.min_open(cfg), fill_price),
                  state="skipped" if left is None else None,
                  passed=left is not None and left >= max(cb.min_open(cfg), fill_price),
                  reason=f"Category {category}; disabled or exempt when no share")
        if left is not None:
            if left < max(cb.min_open(cfg), fill_price):
                return False, "category_budget_full", 0
            headroom = min(headroom, left)
            hard_room = min(hard_room, left)
    de.record("cash", {"cash": cash, "headroom": headroom, "hard_room": hard_room}, 0, passed=headroom > 0)
    if headroom <= 0:
        return False, "no_headroom", 0
    min_val = min_trade_value(cfg, per_stock_cap)

    qty = int(headroom // fill_price)
    de.record("quantity", qty, 1, passed=qty >= 1)
    if qty <= 0:
        return False, "qty_zero", 0

    # Sector concentration
    # OWNER ORDER 2026-10-02 (audit item 7): "Unknown" is not one real
    # sector — it is every name the sector map does not cover, ~950 of the
    # ~1,205 the scan reads since the 1,200-name universe. Counting them as
    # one sector capped ALL unmapped names at 12 held positions at once. The
    # capital cap below already exempted "Unknown" for the same reason; the
    # count cap now does too. Mapped sectors keep the 12-name cap.
    target_sector = cfg.sector_map.get(ticker, "Unknown")
    if target_sector != "Unknown":
        same_sector = sum(
            1 for p in open_positions.values()
            if cfg.sector_map.get(p.ticker, "Unknown") == target_sector
        )
        de.record("sector_count", same_sector, cfg.max_sector_positions, passed=same_sector < cfg.max_sector_positions, reason=target_sector)
        if same_sector >= cfg.max_sector_positions:
            return False, "sector_cap_reached", 0

    else:
        de.record("sector_count", state="unavailable", reason="Sector identity unknown; existing policy exempts unmapped names")

    # P2: sector CAPITAL cap — a count cap alone lets 12 x 2.5% = 30% pile
    # into one sector. Shrink qty to fit the sector budget; reject if none.
    # "Unknown" (unmapped) tickers are exempt — they aren't one real sector.
    sector_cap_frac = getattr(cfg, "max_sector_exposure_pct", None)
    if sector_cap_frac is not None and target_sector != "Unknown":
        sector_notional = sum(
            p.qty * p.entry_price for p in open_positions.values()
            if cfg.sector_map.get(p.ticker, "Unknown") == target_sector
        )
        # AUDIT FIX A9: sector budget follows equity too (same rationale).
        budget = base_capital * sector_cap_frac - sector_notional
        de.record("sector_cap", budget, fill_price, passed=budget >= fill_price, reason=f"Sector cap fraction {sector_cap_frac}; existing notional {sector_notional}")
        if budget < fill_price:
            return False, "sector_exposure_cap", 0
        qty = min(qty, int(budget // fill_price))
        hard_room = min(hard_room, budget)

    else:
        de.record("sector_cap", state="unavailable" if target_sector == "Unknown" else "skipped", reason="Unknown sector or disabled capital cap")

    # v7: PORTFOLIO_HEAT gate (absorbed from G07 research framework).
    # Total open risk-at-stop = sum((entry - stop_price) * qty). Block the new
    # entry if adding it would push heat above max_portfolio_heat_pct of equity.
    heat_cap_pct = getattr(cfg, "max_portfolio_heat_pct", None)
    if heat_cap_pct is not None and current_equity > 0:
        stop_frac = abs(cfg.stop_loss_pct)  # e.g. 0.05 -> 5% risk per position

        # 2026-10-05 ("Go for A"): a held position's risk at stop is read off
        # ITS OWN stop (an ATR-widened momentum stop, an owner's custom stop,
        # a danger-tightened one) — the formula this gate documents. The flat
        # category percentage is only the fallback for a position with no
        # snapshot. A stop already above entry carries no risk at stop.
        def _risk_frac(p) -> float:
            sp = float(getattr(p, "stop_price", 0.0) or 0.0)
            ep = float(getattr(p, "entry_price", 0.0) or 0.0)
            if sp > 0 and ep > 0:
                return max(0.0, (ep - sp) / ep)
            return stop_frac
        existing_heat = sum(
            p.qty * p.entry_price * _risk_frac(p) for p in open_positions.values()
        )
        unit_risk = (fill_price - proposed_stop_price if proposed_stop_price is not None
                     else fill_price * stop_frac)
        remaining = heat_cap_pct * current_equity - existing_heat
        # Also bound the final minimum-ticket round-up, even when the first
        # integer quantity is just under the cap. This is the existing gross
        # price-at-stop policy; fees and gap risk are not called zero.
        if unit_risk > 0:
            hard_room = min(hard_room, max(0.0, remaining) / unit_risk * fill_price)
        new_heat = qty * unit_risk
        de.record("portfolio_heat", {"existing": existing_heat, "proposed": new_heat,
            "equity": current_equity, "initial_stop": proposed_stop_price,
            "unit_price_risk": unit_risk, "costs_included": False}, heat_cap_pct,
            passed=True, reason="Exact proposed stop; category fallback only for legacy callers. Gross stop risk excludes fees, slippage and gaps.")
        if (existing_heat + new_heat) / current_equity > heat_cap_pct:
            # Try to shrink qty to fit remaining heat budget before rejecting.
            if remaining <= 0:
                de.record("portfolio_heat", remaining, 0, passed=False, reason="No remaining risk-at-stop budget")
                return False, "portfolio_heat_cap", 0
            qty = int(remaining / unit_risk) if unit_risk > 0 else qty
            if qty <= 0:
                de.record("portfolio_heat", qty, 1, passed=False, reason="Heat budget cannot fund a whole share")
                return False, "portfolio_heat_cap", 0
            de.record("portfolio_heat", {"existing": existing_heat, "accepted_qty": qty, "accepted_heat": qty * unit_risk}, heat_cap_pct * current_equity, passed=True, reason="Quantity reduced to exact stop risk budget")

    else:
        de.record("portfolio_heat", state="skipped", reason="Heat cap disabled or equity unavailable")

    from . import fees
    from datetime import datetime
    fee_when = when or datetime.utcnow()
    if include_entry_fees:
        try:
            fees.check_instrument(ticker, cfg.sector_map.get(ticker, ""))
            qty = fees.affordable_qty(qty, fill_price, cash, cfg.mode, fee_when, ticker)
        except ValueError as exc:
            de.record("trading_costs", state="unavailable", reason=str(exc))
            return False, str(exc), 0
        if qty <= 0:
            return False, "costs_cash_short", 0

    # OWNER ORDER 2026-10-04: nothing below the minimum opens. A trade that
    # whole-share rounding or a trim left just short (93 x Rs 1,600 =
    # Rs 1,48,800) is rounded UP to the minimum when every money limit above
    # still has room; otherwise it is refused, never opened small.
    if min_val > 0 and qty * fill_price < min_val:
        need = int(math.ceil(min_val / fill_price))
        if (need * fill_price <= hard_room + 1e-6 and
                (not include_entry_fees or fees.entry_total(need, fill_price, cfg.mode, fee_when, ticker) <= cash + 1e-8)):
            qty = need
        else:
            de.record("minimum_value", qty * fill_price, min_val, passed=False, reason="Whole-share rounding cannot fit hard room")
            return False, f"below_min_value_{int(min_val)}", 0
    de.record("minimum_value", qty * fill_price, min_val, passed=True)
    if include_entry_fees:
        de.record("trading_costs", fees.entry_total(qty, fill_price, cfg.mode, fee_when, ticker), cash, passed=True, reason="Notional plus dated buy charges fits cash")
    return True, "ok", qty
