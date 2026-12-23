"""Jinja templates. Adds helpers like `inr()` for Indian rupee formatting."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates


_TEMPLATE_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))


def _logo_url() -> str:
    """Override logo by setting LOGO_URL in Render — e.g. your GitHub avatar
    URL https://github.com/<username>.png. Falls back to the bundled SVG."""
    override = os.environ.get("LOGO_URL", "").strip()
    return override or "/static/img/logo.svg"


def _logo_url_white() -> str:
    override = os.environ.get("LOGO_URL", "").strip()
    return override or "/static/img/logo-white.svg"


from trading.stock_profile import words as _words  # noqa: E402

templates.env.filters["grades"] = _words
templates.env.globals["logo_url"] = _logo_url
templates.env.globals["logo_url_white"] = _logo_url_white

# OWNER 2026-10-11 (items 42/45): the app is MARS now — "put Sourceborn
# below and MARS above & bold"; the top ribbon reads "WELCOME TO SOURCEBORN —
# <name of user>". The name comes from OWNER_NAME in the Render env, else the
# Upstox profile name of the logged-in session, else the account name.
from . import clock as _clock  # noqa: E402

APP_NAME = "MARS"
APP_HOUSE = "Sourceborn"
templates.env.globals["app_name"] = APP_NAME
templates.env.globals["app_house"] = APP_HOUSE
templates.env.globals["ist_now_str"] = _clock.ist_now_str
templates.env.filters["ist"] = _clock.to_ist


def display_name(request: Request | None, user: dict | None) -> str:
    env_name = os.environ.get("OWNER_NAME", "").strip()
    if env_name:
        return env_name
    try:
        if request is not None:
            upstox = (request.session.get("upstox_user_name") or "").strip()
            if upstox:
                return upstox
    except Exception:
        pass
    return str((user or {}).get("name") or "Owner")


templates.env.globals["display_name"] = display_name


def market_state() -> str:
    """The market state the engine last stored (owner order 2026-12-01: shown
    as a small label in the top bar of every page). Reads the in-memory book
    only; never raises, never touches the network or the database."""
    try:
        from . import state
        p = state._PORTFOLIO          # no bootstrap from a template
        reg = str(getattr(p, "last_regime", "") or "").strip() if p is not None else ""
        return reg.replace("_", " ").upper() if reg else ""
    except Exception:
        return ""


templates.env.globals["market_state"] = market_state


def upstox_login(request: Request | None) -> dict | None:
    """Row D23: account, login, last live price. Never raises, never asks anyone."""
    try:
        from . import price_labels
        return price_labels.login(request)
    except Exception:
        return None


templates.env.globals["upstox_login"] = upstox_login


def inr(value: float, digits: int = 0) -> str:
    """Indian-grouping rupee formatter. 2_500_000 -> '25,00,000'."""
    if value is None:
        return "—"
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "—"
    neg = n < 0
    n = abs(n)
    if digits:
        body = f"{n:.{digits}f}"
        whole, frac = body.split(".")
    else:
        whole = f"{int(round(n))}"
        frac = ""
    # Indian grouping: last 3, then every 2
    if len(whole) <= 3:
        out = whole
    else:
        tail = whole[-3:]
        head = whole[:-3]
        chunks = []
        while len(head) > 2:
            chunks.append(head[-2:])
            head = head[:-2]
        if head:
            chunks.append(head)
        chunks.reverse()
        out = ",".join(chunks) + "," + tail
    if frac:
        out = f"{out}.{frac}"
    return ("-" if neg else "") + out


def inr_lakh(value: float) -> str:
    """Compact: 2_500_000 -> '25.00 L', 12_000_000 -> '1.20 Cr'."""
    if value is None:
        return "—"
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "—"
    abs_n = abs(n)
    sign = "-" if n < 0 else ""
    if abs_n >= 10_000_000:
        return f"{sign}{abs_n / 10_000_000:.2f} Cr"
    if abs_n >= 100_000:
        return f"{sign}{abs_n / 100_000:.2f} L"
    if abs_n >= 1000:
        return f"{sign}{abs_n / 1000:.2f} K"
    return f"{sign}{abs_n:.0f}"


def pct(value: float, digits: int = 2) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):+.{digits}f}%"
    except (TypeError, ValueError):
        return "—"


templates.env.filters["inr"] = inr
templates.env.filters["inr_lakh"] = inr_lakh
templates.env.filters["pct"] = pct
templates.env.filters["num"] = lambda v: f"{round(float(v), 2):g}"          # 62, 62.4, 63.47
