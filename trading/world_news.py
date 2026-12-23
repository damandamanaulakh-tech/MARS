"""Row D40: headlines that move a whole market, beside the valuation. Display only.

Five questions to Google News. A headline is kept when its own words are about the
question; shown newest first with its source and day. No verdict: headlines keep
about a week and have no archive, so nothing can be tested.
"""
from __future__ import annotations

import logging
import re
import urllib.parse

import httpx

from . import news_feed

log = logging.getLogger(__name__)
DAYS, PER_TOPIC = 3, 5
#: (name, question, what the headline itself must say)
TOPICS = (
    ("War and borders", '(war OR ceasefire OR missile OR "border tension") (oil OR markets OR Nifty OR India)',
     r"\b(wars?|ceasefire|missiles?|air ?strikes?|border|strait|conflict|truce|invasion)\b"),
    ("Elections", '(election OR "exit poll" OR polls) (Nifty OR Sensex OR markets OR investors) India', r"\b(elections?|exit polls?|assembly|polls|voting|verdict)\b"),
    ("Tariffs and trade", '(tariff OR "trade deal" OR "import duty") India (exports OR stocks OR economy)', r"\b(tariffs?|trade (?:deal|pact|talks|war)|(?:import|export|customs) dut(?:y|ies))\b"),
    ("Sanctions", "sanctions (Russia OR Iran OR China) (oil OR India OR trade)", r"\bsanction(?:s|ed)?\b"),
    ("Rupee and money policy", '(rupee OR RBI OR "Federal Reserve") (dollar OR "interest rate" OR "repo rate")', r"\b(rupee|rbi|fed|federal reserve|repo|rate (?:cut|hike)|interest rates?)\b"),
)


def topic(query: str, about: str, timeout: float = 12.0) -> list:
    """Google's best headlines of one question, newest first. Raises when it does not answer."""
    q = urllib.parse.quote(f"{query} when:{DAYS}d")
    r = httpx.get(f"https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en", headers={"User-Agent": news_feed.UA},
                  timeout=timeout, follow_redirects=True)
    r.raise_for_status()
    if "<rss" not in r.text[:400]:
        raise ValueError("Google News did not answer with a feed")
    rows, seen = [], set()
    for h in news_feed._parse_rss(r.text):                  # Google's own order: the best first
        words = h.title.rsplit(" - ", 1)[0].lower()
        key = " ".join(words.split())[:70]
        if key not in seen and re.search(about, words):
            seen.add(key)
            rows.append(h)
        if len(rows) == PER_TOPIC:
            break
    return [{"title": h.title, "source": h.source, "published": h.published, "url": h.url}
            for h in sorted(rows, key=news_feed._published_at, reverse=True)]


def read() -> dict:
    """{rows: {topic: [...]}, failed: [topic]}"""
    rows, failed = {}, []
    for name, query, about in TOPICS:
        try:
            rows[name] = topic(query, about)
        except Exception as e:                              # noqa: BLE001
            log.warning("world news, %s: %s", name, e)
            failed.append(name)
    return {"rows": rows, "failed": failed}
