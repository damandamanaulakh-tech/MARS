"""Dashboard route.

REBUILT 2026-10-12 on the owner's order (items 30 a-m, 29, 12, 32, 43): one
page called Dashboard — the fund summary on top (capital / allocated /
reserved / used / cash / P&L per segment and in total), the index strip
under it, the full picks and watchlist, the month's equity curve, open
positions, one Status card, breadth and the calendar. The engine-triggers
card, regime card, walk-forward evidence, the ATR panel, the share-candle
chart and the capability panel left this page for the MARS Den (built
separately). Every number here comes from the book or the config.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import auth, market_panels as mp, state
from ..templating import templates


router = APIRouter()


def _ist_now_str() -> str:
    """Owner item 30k: the page date was datetime.utcnow() — WRONG before
    05:30 IST, the owner read yesterday's date every morning. IST, always.
    web/clock.py (same branch) is the one clock; a local fallback keeps
    this page correct if that module is ever absent."""
    try:
        from ..clock import ist_now_str
        return ist_now_str()
    except Exception:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Kolkata")).strftime(
            "%a, %d %b %Y · %H:%M IST")


def _bearish_names() -> set:
    from trading.candles import BEARISH_PATTERNS
    return set(BEARISH_PATTERNS)


def _panel(fn, *args):
    """A broken panel must never take the whole dashboard down with it.
    The wrapper itself lives in market_panels.safe_panel since 2026-10-12
    so /scan shares it; this name stays for the existing guard test."""
    return mp.safe_panel(fn, *args)


def _ifr_window_active(p) -> bool:
    """AUDIT FIX B7 (2026-08-09): the dashboard's "IFR throttle active" badge
    used to latch forever after one fire. Same 22-day window the risk page
    applies."""
    from datetime import date as _date
    try:
        from trading.ifr import ACTIVE_DAYS_AFTER_FIRE
    except ImportError:
        return False
    for d in (p.last_ifr_fire_date, p.last_ifr_ratio_fire_date):
        if not d:
            continue
        try:
            days = (_date.today() - _date.fromisoformat(str(d)[:10])).days
            if 0 <= days <= ACTIVE_DAYS_AFTER_FIRE:
                return True
        except ValueError:
            continue
    return False



def _segment_label(mode: str) -> str:
    """Momentum / Intraday / Short / Swing / Positional for a stored mode."""
    from trading import category_budget as cb
    return cb.LABELS.get(mode, str(mode or "").replace("_", " ").title() or "this segment")

#: OWNER REQUEST 2026-12-01 ("give me a single click on dashboard"): what the
#: Dashboard says after a tap on the Intraday buying button. The codes are
#: settings_routes.INTRADAY_SWITCH_STATES (a test pins the two together).
_INTRADAY_OFF_TEXT = (
    "Intraday buying is OFF. The app still scans and shows intraday picks "
    "but opens none, from its next Intraday pass (a pass already in its buy "
    "step finishes it). Intraday positions you hold keep their stops, targets "
    "and the 15:25 square-off. Your own BUY button still works.")
_INTRADAY_ON_TEXT = (
    "Intraday buying is ON. The Intraday segment scans and buys as usual, "
    "from its next pass.")
_INTRADAY_NOT_SAVED = (
    " The database did NOT confirm the setting: it holds until the app "
    "restarts, then goes back to the stored value. Tap again once the "
    "storage banner is clear.")
INTRADAY_SWITCH_NOTICES = {
    "on": ("ok", _INTRADAY_ON_TEXT),
    "off": ("ok", _INTRADAY_OFF_TEXT),
    "already_on": ("info", "Intraday buying was already ON — nothing changed."),
    "already_off": ("info", "Intraday buying was already OFF — nothing changed."),
    "on_not_saved": ("warn", _INTRADAY_ON_TEXT + _INTRADAY_NOT_SAVED),
    "off_not_saved": ("warn", _INTRADAY_OFF_TEXT + _INTRADAY_NOT_SAVED),
    "bad_request": ("warn", "The Intraday switch was NOT changed: the request "
                            "named neither ON nor OFF."),
}


def _intraday_switch(cfg, code) -> dict:
    """The one-tap Intraday buying switch: its state now, and the line to
    print when this page is the landing of a tap."""
    notice = None
    if code in INTRADAY_SWITCH_NOTICES:
        level, text = INTRADAY_SWITCH_NOTICES[code]
        notice = {"code": code, "level": level, "text": text}
    return {"on": bool(getattr(cfg, "intraday_entries_enabled", True)),
            "notice": notice}


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    user = auth.current_user(request)
    p = state.portfolio()
    cfg = state.cfg()

    # Live marks via the 60s-cached Upstox-first router; entry-price fallback.
    tickers = [pos.ticker for pos in p.positions.values()]
    live_prices, quotes_live = state.marks(tickers)
    # row S20 (review of 15 Dec, round 2): a holding whose split/bonus is still
    # open is valued at its last price on its own basis, never at a price that
    # already shows the action (that read as a false loss)
    from zoneinfo import ZoneInfo
    from trading.portfolio_marks import book_prices as _book_prices, valuation_price as _vp
    _today = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
    try:        # row S23 (review): a split/bonus due today and not applied yet
        _due = state.engine()._ca_due_not_applied(list(live_prices or {}), _today)
    except Exception:                                   # noqa: BLE001
        _due = set()
    shown = _book_prices(p, live_prices, _today, due=_due)
    held_out = {t for t in tickers if t in live_prices and t not in shown}
    live_prices = shown
    prices = {pos.ticker: (_vp(pos) if pos.ticker in held_out
                           else live_prices.get(pos.ticker, pos.entry_price))
              for pos in p.positions.values()}
    # How many held names actually carry a LIVE mark: the fund block labels
    # itself "entry marks" when none do, and says "N of M" when some do —
    # a partial fetch must never wear the word live over an entry price.
    live_count = sum(1 for t in tickers if t in live_prices)
    deployed = p.deployed_value(prices)

    # ---- Fund summary (owner item 30b): per segment + total ----
    fund = _panel(mp.fund_summary, p, cfg, prices, live_count)

    # ---- Today's Picks + Watchlist (top-scored picks NOT held) ----
    held = set(p.positions.keys())
    def _score_of(row: dict) -> float:
        for k in ("score", "final_score", "blended_score", "total_score"):
            if k in row:
                try:
                    return float(row[k])
                except (TypeError, ValueError):
                    pass
        return 0.0
    picks_raw = sorted((p.last_scan_picks or []), key=_score_of, reverse=True)
    _CANDLE_LABELS = {
        "breakout": "✓ Breakout", "urr": "✓ URR retest",
        "engulfing": "✓ Engulfing", "hammer": "✓ Hammer",
        "morning_star": "✓ Morning Star", "piercing": "✓ Piercing",
        "tweezer_bottom": "✓ Tweezer", "three_soldiers": "✓ 3 Soldiers",
        "no_pattern": "⏳ waiting", "insufficient_bars": "· no data",
        "disabled": "—", "": "—",
    }
    # Owner item 30c: the FULL list (was [:6]); each row stays light — the
    # expand-on-click detail (_pick_detail.html) gets only what it renders.
    today_picks = [{
        "ticker": r.get("ticker", "?"),
        "score": round(_score_of(r), 1),
        "last_close": r.get("last_close"),
        "held": r.get("ticker") in held,
        "candle": _CANDLE_LABELS.get(r.get("candle", ""), r.get("candle", "—")),
        # the raw structure name, so a bearish name can never style green
        # (styling derives from candles.BEARISH_PATTERNS, the 18->34 lesson)
        "candle_key": str(r.get("candle", "") or ""),
        # expand-row detail (_pick_detail.html): pass through what the scan stored
        "components": r.get("components") or {},
        "candles": r.get("candles"),
        "timing_pass": r.get("timing_pass"),
        "reasoning": r.get("reasoning", ""),
    } for r in picks_raw]
    # F5: why a watchlist pick was NOT bought (join with the scan's skips)
    _SKIP_LABELS = {
        "reserve": "cash reserve", "cash": "no cash",
        "sector_exposure_cap": "sector cap", "below_min_value": "too small",
        "correlated": "correlated", "liquidity": "illiquid", "stale": "stale data",
        "throttle_zero": "throttled", "already_held": "held",
    }
    def _blocked_reason(tkr: str) -> str:
        for s in (p.last_scan_skipped or []):
            if s.get("ticker") == tkr:
                raw = str(s.get("reason", s.get("why", "")))
                if raw.startswith("candle_wait"):
                    return "⏳ waiting candle"
                for key, lab in _SKIP_LABELS.items():
                    if key in raw:
                        return f"⛔ {lab}"
                return f"⛔ {raw[:18]}"
        return ""
    # Owner item 30c: the FULL watchlist (was [:8]).
    # Owner order 2026-11-26 ("Watch Floor - 55 and above"): the list is the
    # scored names from the watch floor up, each labelled against the buy
    # mark of the pass that scored it; names under the floor are counted,
    # not listed. The marks come from the stored scan record, so the label
    # can never be judged against a different category's mark.
    _matrix = p.scan_matrix if isinstance(p.scan_matrix, dict) else {}
    try:
        buy_floor = float(_matrix.get("score_floor", cfg.min_score_to_enter))
    except (TypeError, ValueError):
        buy_floor = float(cfg.min_score_to_enter)
    watch_floor = float(getattr(cfg, "watch_floor", 55.0) or 0.0)
    watch_mode = str(_matrix.get("mode") or getattr(cfg, "mode", "") or "")
    _not_held = [r for r in picks_raw if r.get("ticker") not in held]
    watchlist = [{
        "ticker": r.get("ticker", "?"),
        "score": round(_score_of(r), 1),
        "last_close": r.get("last_close"),
        "blocked": _blocked_reason(r.get("ticker", "")),
        "label": mp.watch_label(_score_of(r), buy_floor, watch_floor),
    } for r in _not_held if mp.watch_label(_score_of(r), buy_floor, watch_floor)]
    watch_below = len(_not_held) - len(watchlist)

    # The "why not today" block (item 32) left the page on the owner's
    # 2026-10-12 screenshot markup; market_panels.why_not_today stays (pure,
    # tested). Owner 2026-10-21 ("why there is no pop for gates or book, how
    # do i know its blocked"): the WHY NO BUY card reads the rotation's own
    # per-category record (web/why_no_buy.py) — the engine's words, no guess.
    from ..clock import ist_today_iso
    from .. import why_no_buy as _wnb
    why_no_buy = _panel(_wnb.card, p, cfg, ist_today_iso())

    deployed_pct = (deployed / cfg.starting_capital * 100) if cfg.starting_capital else 0

    # Equity curve (owner item 30d): the current month, one point per day,
    # the previous month beside it. Real marks only — p.equity_history.
    eq = _panel(mp.equity_month_series, p.equity_history) or {}

    # F6: rotation suggestions — positions >=90% to target + a pick to fund
    try:
        from trading.rotation import rotation_suggestions
        rotations = rotation_suggestions(p.positions, prices, watchlist, cfg)
    except Exception:
        rotations = []

    # Engine tweaks: surface anything the engine is overriding vs config baseline
    tweaks = []
    if deployed_pct < 60:
        # The old line promised a "target 60-70%" — that deployment target
        # left the code on 2026-10-04 (category shares replaced it). Say
        # what is true: the rotations buy what clears the gates.
        tweaks.append(f"Deployment {deployed_pct:.0f}% of capital — the 09:20 and "
                      "14:30 rotations add what clears the gates; the 'Why not "
                      "today' rows in the fund block name any block recorded.")
    if cfg.cash_reserve_pct > 0.25:
        tweaks.append(f"Cash reserve raised to {cfg.cash_reserve_pct*100:.0f}% by regime classifier (defensive tilt).")
    if cfg.mode == "intraday":
        tweaks.append("Intraday mode active — all positions auto-square-off at 15:25 IST.")
    # FIXED 2026-08-29 (owner: "fix the DAILY_SCHEDULER dashboard bug").
    # This read was `!= "1"`, so an UNSET variable — the default, and what
    # render.yaml actually ships — printed "Daily auto-scan is OFF" while
    # the scheduler was running the 09:20 pass every morning. Both now read
    # scheduler.daily_enabled(), the single source of truth.
    from ..scheduler import daily_enabled
    if not daily_enabled():
        tweaks.append("Daily auto-scan is OFF (DAILY_SCHEDULER=0 in Render env). "
                      "Remove that variable, or set it to 1, to turn the "
                      "automatic 09:20 IST scan back on.")

    # 2026-09-24: the OAuth callback always redirected here with the outcome
    # in the URL, and this page never read it — a failed connect looked like
    # nothing happened. Now every outcome the callback can report is shown.
    from .upstox import CONNECT_NOTICES
    upstox_notice = None
    code = (request.query_params.get("upstox_error")
            or request.query_params.get("upstox_warn"))
    if code:
        level, text = CONNECT_NOTICES.get(
            code, ("error", f"Upstox login did not complete ({code})."))
        # Owner screenshot 2026-09-24 19:15 IST: the amber bar told them to
        # go find a journal line — which only exists as a CSV download. The
        # database's own words belong ON the bar (this is the owner's
        # authenticated page; /healthz stays value-free).
        from .. import db as _db
        if code == "token_not_persisted" and _db.LAST_TOKEN_SAVE_ERROR:
            text = f"{text} Database said: {_db.LAST_TOKEN_SAVE_ERROR}"
        # 2026-09-26: Upstox's own words + the redirect_uri the app sent, so
        # the owner can hold it against the developer page line by line.
        from .upstox import LAST_APP_REJECTION as _rej
        if code == "app_rejected" and _rej:
            text = (f"{text} Upstox said: {_rej.get('code')} "
                    f"{_rej.get('message')}. The app sent redirect_uri = "
                    f"{_rej.get('redirect_uri')} with an API key ending "
                    f"…{_rej.get('client_id_tail')}. On upstox.com → Developer "
                    f"Apps, the app with that key must list exactly that "
                    f"redirect URL (same https, same path, no trailing slash, "
                    f"no spaces).")
        upstox_notice = {"level": level, "code": code, "text": text}

    return templates.TemplateResponse(
        request, "dashboard.html",
        {
            "user": user,
            "upstox_notice": upstox_notice,
            "intraday_switch": _intraday_switch(
                cfg, request.query_params.get("intraday")),
            "filings": (p.filings or [])[:12],
            "active": "dashboard",
            # Owner item 30k: IST, formatted "%a, %d %b %Y · %H:%M IST"
            "today": _ist_now_str(),
            "fund": fund,
            # the count feeds the OPEN POSITIONS button; the table itself left
            # the dashboard (owner 2026-10-12 markup) — it lives on /positions
            "positions": sorted(p.positions.values(), key=lambda x: x.ticker),
            "last_scan": p.last_scan,
            # Owner item 12: a STATE (Nifty vs its 200-DMA), never a forecast
            "regime": (p.last_regime or "—").upper(),
            # owner order 2026-12-01: a pending or refused book correction is shown
            "book_true_up": dict(getattr(state, "BOOK_TRUE_UP_LAST", {}) or {}),
            "quote_source": state.quote_source_status(),
            "db_status": state.db_status(),
            "current_mode": getattr(cfg, "mode", "swing"),
            "mode_choices": [
                ("intraday", "Intraday"),
                ("short", "Short"),
                ("swing", "Swing"),
                ("positional", "Positional"),
                ("nifty200_momentum", "N200 Momentum"),
            ],
            "eq": eq,
            "tweaks": tweaks,
            "quotes_live": quotes_live,
            "prices": prices,
            "today_picks": today_picks,
            "watchlist": watchlist,
            "watch": {"floor": watch_floor, "buy_floor": buy_floor,
                      "segment": _segment_label(watch_mode),
                      "below": watch_below},
            # derived from the registry so a new bearish structure can never
            # show as a green chip here (the 18->34 expansion caught this)
            "bearish_names": _bearish_names(),
            # Owner ask 2026-07-30 (5 reference mockups): index strip, market
            # breadth, event calendar and the horizons. All real data — see
            # web/market_panels.py. The sector strip and scan coverage moved
            # to /scan, evidence and ATR to the MARS Den (owner 2026-10-12).
            "index_strip": _panel(mp.index_strip),
            "market_gap": _panel(mp.market_gap_panel, p),
            "global_markets": _panel(mp.global_market_panel),
            "breadth": _panel(mp.breadth_panel),
            "why_no_buy": why_no_buy,
            "events": _panel(mp.events_panel),
            "horizons": _panel(mp.horizons_panel),
            "gates": _panel(mp.gates_in_force, cfg),
            "rotations": rotations,
        },
    )
