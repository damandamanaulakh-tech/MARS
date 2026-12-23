"""Row D37 (23 Dec 2026): the data pages say when a sector-membership list
stopped refreshing, since when, and which copy is still in use."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from trading import sector_identity as si
from trading.config import Config
from trading.engine import TradingEngine
from trading.paper import Portfolio
from web import auth, db, resource_feed as rf, state
from web.main import app

NOW = datetime(2026, 12, 23, 3, 30, tzinfo=timezone.utc)      # 09:00 IST
SEEN = (NOW - timedelta(hours=1)).isoformat()                  # read an hour ago
FAILED_AT = datetime(2026, 12, 20, 3, 20, tzinfo=timezone.utc)  # 20 Dec 08:50 IST


def snapshot(failing=None, *, observed=SEEN, with_attempts=True, skip=()):
    """Every real list, read at `observed`; `failing` maps a list name to the
    attempt record stored for it."""
    failing = failing or {}
    sources = {name: {"rows": {}, "observed_at": observed, "count": 10, "url": si.URLS[name]}
               for name in si.FILES if name not in skip}
    out = {"schema": 1, "sources": sources}
    if with_attempts:
        out["attempts"] = {name: failing.get(name) or {"status": "observed", "at": SEEN, "count": 10}
                           for name in si.FILES}
    return out


def cement_failing(**extra):
    return {"Cement": {"status": "unavailable", "at": SEEN, "error_type": "ReadTimeout",
                       "retained_observation": None, "failed_since": FAILED_AT.isoformat(), **extra}}


@pytest.fixture
def lists(monkeypatch):
    box = {"snap": snapshot()}
    monkeypatch.setattr(si, "_reader", lambda: box["snap"])
    return box


@pytest.fixture
def cache(monkeypatch):
    from trading import online_resources as source
    monkeypatch.setattr(rf, "_VOLATILE", {})
    monkeypatch.setattr(db, "LAST_RESOURCE_READ_ERROR", "")
    monkeypatch.setattr(db, "LAST_MACRO_RESOURCE_READ_ERROR", "")
    monkeypatch.setattr(db, "load_resource_feeds", lambda: {})
    monkeypatch.setattr(db, "latest_macro_resources", lambda: [])
    monkeypatch.setattr(db, "latest_cash_flow_resources", lambda: {"fii": {}, "dii": {}})
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(source, "FEEDS", [])
    monkeypatch.setattr(state, "portfolio", lambda: SimpleNamespace(news_watch={}))


def row(now=NOW):
    rows = [r for r in rf.resource_view(now)["sources"] if r["key"] == "sector_lists"]
    assert len(rows) == 1, rows
    return rows[0]


# ---- the data page (/resources) ------------------------------------------------

def test_all_lists_fresh_reads_stored_with_no_failure_text(cache, lists):
    r = row()
    assert r["status"] == "STORED" and r["error"] == ""
    assert r["reason"].startswith("15 of 15 official lists held.")
    assert r["as_of"] == SEEN and r["last_attempt"] == SEEN and r["last_success"] == SEEN
    assert "08:50, 12:50 and 16:50 IST" in r["remedy"]
    assert r["url"] == si.URLS["Total Market"]


def test_a_failing_list_shows_failed_since_in_india_time_and_what_is_kept(cache, lists):
    lists["snap"] = snapshot(cement_failing(), skip=("Cement",))
    r = row()
    assert r["status"] == "PARTIAL"
    assert "Cement: refresh failed since 2026-12-20 08:50 IST (ReadTimeout); no earlier copy is held" in r["error"]
    assert r["reason"].startswith("14 of 15 official lists held.")
    assert r["last_success"] == ""        # the lists are not all good: no success is claimed

    kept = cement_failing(http_status=301)
    kept["Cement"]["error_type"] = "HTTPStatusError"
    lists["snap"] = snapshot(kept)        # an earlier copy of the Cement list is held
    r = row()
    assert "Cement: refresh failed since 2026-12-20 08:50 IST (HTTP 301); still using the list read 2026-12-23 08:00 IST" in r["error"]


def test_every_list_failing_reads_failed_and_an_old_record_without_the_date_still_renders(cache, lists):
    old_shape = {name: {"status": "unavailable", "at": FAILED_AT.isoformat(), "error_type": "ConnectError",
                        "retained_observation": SEEN} for name in si.FILES}
    lists["snap"] = snapshot(old_shape)
    r = row()
    assert r["status"] == "FAILED"
    assert r["error"].count("refresh failed since 2026-12-20 08:50 IST (ConnectError)") == len(si.FILES)


def test_seed_only_and_stale_copies_are_not_called_stored(cache, lists):
    lists["snap"] = snapshot(with_attempts=False, skip=("Cement",))
    r = row()
    assert r["status"] == "PARTIAL"
    assert "Never read: Cement." in r["reason"] and "No refresh has been saved yet" in r["reason"]
    old = (NOW - timedelta(days=si.MAX_AGE_DAYS, hours=1)).isoformat()
    lists["snap"] = snapshot(observed=old)
    assert row()["status"] == "STALE"
    lists["snap"] = snapshot(observed=(NOW + timedelta(hours=2)).isoformat())   # a copy dated after now
    assert row()["status"] == "STALE"
    lists["snap"] = {"schema": 1, "sources": {}}
    assert row()["status"] == "DATA_NEEDED"


def test_a_fault_reading_the_lists_costs_only_that_row(cache, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("store down")
    monkeypatch.setattr(si, "snapshot", boom)
    view = rf.resource_view(NOW)
    assert [r for r in view["sources"] if r["key"] == "sector_lists"] == []
    assert any(r["key"] == "upstox" for r in view["sources"])     # the rest of the page is there


def test_the_resources_page_prints_the_row(cache, lists, monkeypatch):
    lists["snap"] = snapshot(cement_failing(), skip=("Cement",))
    monkeypatch.setattr(auth, "current_user", lambda r: {"role": "owner", "email": "fixture"})
    page = TestClient(app).get("/resources")
    assert page.status_code == 200
    body = page.text
    assert 'data-resource-source="sector_lists"' in body
    assert "NSE sector membership lists" in body
    assert "Cement: refresh failed since 2026-12-20 08:50 IST (ReadTimeout)" in body
    assert "PARTIAL" in body
    monkeypatch.setattr(auth, "current_user", lambda r: {"role": "viewer", "email": "fixture"})
    assert TestClient(app).get("/resources").status_code == 403


# ---- /market-context (the per-list lines) ---------------------------------------

@pytest.fixture
def owner(tmp_path, monkeypatch):
    cfg = Config(state_dir=str(tmp_path)); p = Portfolio.fresh(cfg); e = TradingEngine(cfg, p)
    monkeypatch.setattr(state, "portfolio", lambda: p)
    monkeypatch.setattr(state, "cfg", lambda: cfg)
    monkeypatch.setattr(state, "engine", lambda: e)
    monkeypatch.setattr(auth, "current_user", lambda r: {"role": "owner", "email": "fixture"})
    monkeypatch.setattr(db, "is_connected", lambda: False)
    return TestClient(app)


def test_market_context_marks_the_failing_list_with_its_date(owner, lists):
    lists["snap"] = snapshot(cement_failing(), skip=("Cement",))
    page = owner.get("/market-context")
    assert page.status_code == 200
    body = " ".join(page.text.split())
    assert 'data-source-failed-since="Cement"' in body
    assert "refresh failed since 2026-12-20 08:50 IST" in body
    assert "no earlier copy is held" in body
    assert body.count("data-source-failed-since=") == 1          # only the failing list is marked


def test_market_context_renders_old_records_seed_only_and_a_moved_address(owner, lists):
    moved = {"IT": {"status": "unavailable", "at": FAILED_AT.isoformat(), "error_type": "HTTPStatusError",
                    "http_status": 301, "retained_observation": SEEN}}      # no failed_since: stored before D37
    lists["snap"] = snapshot(moved)
    body = " ".join(owner.get("/market-context").text.split())
    assert 'data-source-failed-since="IT"' in body and "HTTP 301" in body
    assert "refresh failed since 2026-12-20 08:50 IST" in body
    assert "still using the list read 2026-12-23 08:00 IST" in body

    lists["snap"] = snapshot(with_attempts=False)
    page = owner.get("/market-context")
    assert page.status_code == 200 and "data-source-failed-since=" not in page.text
