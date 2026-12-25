"""/chart/{ticker} — the visual candle chart page (owner ask 2026-07-29).

Display only: the engine's decisions never read this page. It exists so the
owner can SEE the bars the engine read — candles, volume, every structure
fired on the exact bar it fired, and the entry/stop/target lines for a held
position. No data = DATA_NEEDED on screen, never a fake chart.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import auth, state
from ..candle_chart import (CHART_BARS, _PATTERN_TAIL, load_ohlcv,
                            per_bar_structures, render_svg)
from ..templating import templates

log = logging.getLogger(__name__)
router = APIRouter()

# Stored sessions read for the segment card (momentum needs 252 + a margin).
CARD_BARS = 420


def _listed(ticker: str) -> tuple:
    """(TICKER.NS, whether it is held or on the exchange's list)."""
    from trading.universes import load_full_universe
    ticker = ticker.upper().strip()
    ticker = ticker if ticker.endswith((".NS", ".BO")) else ticker + ".NS"
    return ticker, ticker in state.portfolio().positions or ticker in set(load_full_universe())


@router.get("/chart/{ticker}/revalue", response_class=HTMLResponse)
def chart_revalue(request: Request, ticker: str):
    """Row D41: fair value with a typed change in sales or margin. Owner only; nothing is stored."""
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    from .. import revalue
    ticker, known = _listed(ticker)
    change, wrong = revalue.parse(request.query_params)
    got = {"why": wrong} if wrong else revalue.run(ticker, change) if known else {"why": f"{ticker} is not on the exchange's list."}
    return templates.TemplateResponse(request, "_revalue.html", {"ticker": ticker, "got": got})


@router.get("/chart/{ticker}/news", response_class=HTMLResponse)
def chart_news(request: Request, ticker: str):
    """Row D6: headlines and exchange filings of any listed stock, asked for when the card opens."""
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    from trading import company_filings
    from .. import company_news
    ticker, known = _listed(ticker)
    news = company_news.for_card(ticker) if known else None
    return templates.TemplateResponse(request, "_company_news.html", {"ticker": ticker, "news": news, "order_kind": company_filings.ORDER})


@router.get("/chart/{ticker}/checks", response_class=HTMLResponse)
def chart_checks(request: Request, ticker: str):
    """Shipment set 2, part 3: grades, levels, ranks and formula checks, worked out when the section opens."""
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    from .. import stock_checks
    ticker, known = _listed(ticker)
    return templates.TemplateResponse(request, "_stock_checks.html", {"ticker": ticker, "c": stock_checks.view(ticker) if known else None})


@router.get("/chart/{ticker}", response_class=HTMLResponse)
def chart_page(request: Request, ticker: str):
    if not auth.current_user(request):
        return RedirectResponse("/login", status_code=303)
    ticker = ticker.upper().strip()
    if not ticker.endswith((".NS", ".BO")):
        ticker += ".NS"

    # One stored read. The chart keeps the same bars it always drew; the
    # segment card needs about a year more (momentum reads 252 sessions).
    full = load_ohlcv(ticker, tail=CARD_BARS)
    df = full.tail(_PATTERN_TAIL) if full is not None else None
    svg, recent, levels, last_bar = "", [], [], None
    if df is not None and not df.empty:
        hits = per_bar_structures(df, bars=CHART_BARS)
        pos = state.portfolio().positions.get(ticker)
        cfg = state.cfg()
        if pos is not None:
            entry = float(pos.entry_price)
            stop = float(pos.stop_price) or round(
                entry * (1 + cfg.stop_loss_pct), 2)
            target = float(pos.target_price) or round(
                entry * (1 + cfg.take_profit_pct), 2)
            levels = [("entry", entry, "#334155"),
                      ("stop", stop, "#dc2626"),
                      ("target", target, "#059669")]
        svg = render_svg(df, hits, levels)
        tail = df.dropna(subset=["Close"]).tail(CHART_BARS)
        dates = list(tail.index)
        last_bar = dates[-1].strftime("%d %b %Y") if dates else None
        # most recent fires first, newest bars at the top of the list
        for i in sorted(hits, reverse=True)[:12]:
            ts = dates[i]
            recent.append({
                "date": ts.strftime("%d %b") if hasattr(ts, "strftime") else str(ts),
                "names": [{"name": nm.replace("_", " "),
                           "key": nm, "bear": fam == "bear"}
                          for nm, fam in hits[i]],
            })

    # Owner order 2026-11-26: the stock page shows target prices and the
    # five segments. Display only; a fault hides the card, never the page.
    card = None
    try:
        from .. import stock_card
        card = stock_card.build(ticker, full, state.portfolio(), state.cfg(),
                                state.engine().mode_cfg)
    except Exception:
        log.exception("stock card failed for %s", ticker)

    # Rows D1, D31, D32: what NSE's evening files say about this stock.
    from .. import nse_files
    facts = nse_files.stock_facts(ticker)
    if facts is not None and full is not None and not full.empty:       # row D2
        try:
            from trading.signals import futures_oi
            facts["oi"] = futures_oi.reading(ticker, full["Close"])
            facts["oi_scored"] = futures_oi.in_score()
        except Exception:
            log.exception("open-interest reading of %s", ticker)

    # Row D27: bars after `upstox_end` came from NSE's evening file.
    nse_after = None
    try:
        from .. import db
        ends = db.history_ends(ticker) if svg else {}
        if "upstox_end" in ends and str(ends.get("end") or "") > str(ends["upstox_end"]):
            nse_after = ends["upstox_end"] or "the first bar"
    except Exception:
        log.exception("bar source of %s", ticker)

    return templates.TemplateResponse(
        request, "chart.html",
        {
            "nse_after": nse_after,
            "nse_facts": facts,
            "user": auth.current_user(request),
            "active": "scan",
            "ticker": ticker,
            "card": card,
            "svg": svg,
            "recent": recent,
            "levels": levels,
            "last_bar": last_bar,
            "bars": CHART_BARS,
        },
    )
