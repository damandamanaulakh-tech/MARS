"""NSE's published trading holidays for the years after 2026.

`calendars.py` and `intraday_bars.py` hold the 2026 list, and three frozen
studies keep a fingerprint of both files, so neither may change by a byte
(docs/repairs/WORKFLOW.md). A new year is added here instead and handed to
both when the package loads (`trading/__init__.py`), before anything can ask
whether a day is a trading day.

To add a year: take the dates from NSE's own yearly circular of the CAPITAL
MARKET segment, "Trading holidays for the calendar year ...". Never guess one,
and never take the clearing house's SETTLEMENT holidays: banks close on some
days on which shares still trade (in 2027: 19 Feb, 1 Apr, 7 Apr, 20 May).
What the two files say of 2027 in their own comments (only fixed holidays
known), and the label "verified_regular_sessions_2026" that one of them writes
beside bars of any verified year, are out of date and stay: they may not change.

A year with no list stays unverified, as before: nothing is bought or sold on
the public one-minute prices of that year.
"""
from __future__ import annotations

from datetime import date

#: {year: {"circular", "dated", "days": {day: what NSE calls it}}}
EQUITY_HOLIDAYS: dict[int, dict] = {
    # https://nsearchives.nseindia.in/content/circulars/CMTR78111.pdf, read
    # 25 Dec 2026; the F&O circular (NSE/FAOP/78112) lists the same days.
    2027: {"circular": "NSE/CMTR/78111", "dated": date(2026, 12, 22), "days": {
        date(2027, 1, 26): "Republic Day",
        date(2027, 3, 10): "Id-Ul-Fitr (Ramadan Eid)",
        date(2027, 3, 22): "Holi",
        date(2027, 3, 26): "Good Friday",
        date(2027, 4, 14): "Dr. Baba Saheb Ambedkar Jayanti",
        date(2027, 4, 15): "Shri Ram Navami",
        date(2027, 4, 19): "Shri Mahavir Jayanti",
        date(2027, 5, 17): "Bakri Id",
        date(2027, 6, 16): "Muharram",
        # Closed but for the short Muhurat session (NSE gives its hours later);
        # MARS does not trade in it, as in every year.
        date(2027, 10, 29): "Diwali Laxmi Pujan",
        # On a Saturday or a Sunday, listed by NSE all the same.
        date(2027, 3, 6): "Mahashivratri",
        date(2027, 5, 1): "Maharashtra Day",
        date(2027, 8, 15): "Independence Day",
        date(2027, 9, 4): "Ganesh Chaturthi",
        date(2027, 10, 2): "Mahatma Gandhi Jayanti",
        date(2027, 10, 9): "Dussehra",
        date(2027, 10, 30): "Diwali-Balipratipada",
        date(2027, 11, 14): "Prakash Gurpurb Sri Guru Nanak Dev",
        date(2027, 12, 25): "Christmas",
    }},
}


def install() -> None:
    """Give the days to the calendar and mark their years as verified. The
    calendar's list is added to in place: others hold the same list."""
    from . import calendars, intraday_bars
    for year in EQUITY_HOLIDAYS.values():
        for day in sorted(year["days"]):
            if day not in calendars.NSE_FIXED_HOLIDAYS:
                calendars.NSE_FIXED_HOLIDAYS.append(day)
    intraday_bars.VERIFIED_CALENDAR_YEARS = (intraday_bars.VERIFIED_CALENDAR_YEARS
                                             | frozenset(EQUITY_HOLIDAYS))
