"""Row D37 (23 Dec 2026): a sector-membership list that stops answering must
say so and since when; and the list fetch sends the browser header without
which niftyindices.com (the Cement list) never answers."""
from datetime import datetime, timedelta, timezone

import pytest

from trading import sector_identity as si

T0 = datetime(2026, 12, 20, 3, 20, tzinfo=timezone.utc)
T1 = T0 + timedelta(hours=4)
T2 = T0 + timedelta(days=2)

HEAD = b"Company Name,Industry,Symbol,Series,ISIN Code\n"


def good_csv(n=6):
    rows = [f"Company {i},Information Technology,CO{i},EQ,INE{i:03d}A01010" for i in range(n)]
    return HEAD + "\n".join(rows).encode() + b"\n"


class Moved(Exception):
    """Shaped like httpx.HTTPStatusError: it carries the response."""
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.response = type("R", (), {"status_code": status})()


@pytest.fixture
def two_lists(monkeypatch):
    monkeypatch.setattr(si, "URLS", {"IT": "it", "Bank": "bank"})


def fetcher(fail=(), error=RuntimeError("offline")):
    def fetch(url):
        if url in fail:
            raise error
        return good_csv()
    return fetch


def test_the_first_failure_is_dated_and_a_repeat_keeps_that_date(two_lists):
    first = si.refresh(None, T0, fetcher(fail={"bank"}))
    bank = first["attempts"]["Bank"]
    assert bank["status"] == "unavailable" and bank["failed_since"] == T0.isoformat()
    assert "failed_since" not in first["attempts"]["IT"]

    second = si.refresh(first, T1, fetcher(fail={"bank"}))
    bank = second["attempts"]["Bank"]
    assert bank["at"] == T1.isoformat()            # the newest attempt ...
    assert bank["failed_since"] == T0.isoformat()  # ... but the run of failures began at T0

    third = si.refresh(second, T2, fetcher(fail={"bank"}))
    assert third["attempts"]["Bank"]["failed_since"] == T0.isoformat()


def test_a_good_read_ends_the_run_and_a_later_failure_starts_a_new_date(two_lists):
    failed = si.refresh(None, T0, fetcher(fail={"bank"}))
    healed = si.refresh(failed, T1, fetcher())
    assert healed["attempts"]["Bank"]["status"] == "observed"
    assert "failed_since" not in healed["attempts"]["Bank"]
    again = si.refresh(healed, T2, fetcher(fail={"bank"}))
    assert again["attempts"]["Bank"]["failed_since"] == T2.isoformat()
    # the list read at T1 is kept and named
    assert again["attempts"]["Bank"]["retained_observation"] == T1.isoformat()
    assert again["sources"]["Bank"]["observed_at"] == T1.isoformat()


def test_a_failure_stored_before_this_row_dates_the_run_by_its_own_time(two_lists):
    old_shape = {"schema": 1, "sources": {}, "attempts": {
        "Bank": {"status": "unavailable", "at": T0.isoformat(), "error_type": "ReadTimeout",
                 "retained_observation": None}}}
    out = si.refresh(old_shape, T1, fetcher(fail={"bank"}))
    assert out["attempts"]["Bank"]["failed_since"] == T0.isoformat()


def test_a_moved_address_is_recorded_with_its_http_status(two_lists):
    out = si.refresh(None, T0, fetcher(fail={"bank"}, error=Moved(301)))
    assert out["attempts"]["Bank"]["http_status"] == 301
    plain = si.refresh(None, T0, fetcher(fail={"bank"}))
    assert "http_status" not in plain["attempts"]["Bank"]


def test_the_list_fetch_sends_a_browser_header_and_follows_no_redirect(monkeypatch):
    """Measured 23 Dec 2026: niftyindices.com holds a request with no browser
    User-Agent open until it times out and answers the same request with one
    in under a second. archives.nseindia.com answers 200 with no redirect."""
    import httpx
    seen = []

    class Reply:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def raise_for_status(self): return None
        def iter_bytes(self): yield good_csv()

    def stream(method, url, **kwargs):
        seen.append((method, url, kwargs))
        return Reply()

    monkeypatch.setattr(httpx, "stream", stream)
    monkeypatch.setattr(si, "URLS", {"IT": si.URLS["IT"], "Cement": si.URLS["Cement"]})
    out = si.refresh(None, T0)
    assert {a["status"] for a in out["attempts"].values()} == {"observed"}
    assert len(seen) == 2
    for method, url, kwargs in seen:
        assert method == "GET"
        agent = kwargs["headers"]["User-Agent"]
        assert agent.startswith("Mozilla/"), agent
        assert kwargs["follow_redirects"] is False
        assert 0 < kwargs["timeout"] <= 10


def test_health_names_the_failing_list_its_date_and_what_is_still_used(two_lists, monkeypatch):
    monkeypatch.setattr(si, "FILES", {"IT": "a.csv", "Bank": "b.csv"})
    good = si.refresh(None, T0, fetcher())
    bad = si.refresh(good, T1, fetcher(fail={"bank"}, error=Moved(302)))
    info = si.health(bad, T2)
    assert info["total"] == 2 and info["usable"] == 2
    assert [r["name"] for r in info["failing"]] == ["Bank"]
    row = info["failing"][0]
    assert row["failed_since"] == T1.isoformat() and row["observed_at"] == T0.isoformat()
    assert row["usable"] is True and row["http_status"] == 302 and row["error_type"] == "Moved"
    healthy = next(r for r in info["rows"] if r["name"] == "IT")
    assert healthy["failing"] is False and healthy["failed_since"] == "" and healthy["http_status"] is None
    assert info["never_observed"] == [] and info["too_old"] == []
    assert info["oldest_observation"] == T0.isoformat() and info["newest_observation"] == T1.isoformat()


@pytest.mark.parametrize("observed,reason", [
    (T0, None), (T0 - timedelta(days=si.MAX_AGE_DAYS), None),
    (T0 - timedelta(days=si.MAX_AGE_DAYS, seconds=1), "source_stale"),
    (T0 + timedelta(seconds=1), "source_observed_in_future"),
    ("2026-12-19", "source_time_unavailable"), (None, "source_time_unavailable"), ("junk", "source_time_unavailable")])
def test_a_decision_and_the_page_apply_one_age_rule(observed, reason):
    """`resolve` (decisions) and `health` (pages) must agree on every age."""
    stamp = observed.isoformat() if isinstance(observed, datetime) else observed
    data = {"schema": 1, "sources": {"IT": {"observed_at": stamp, "url": "u", "sha256": "0" * 64, "rows": {
        "AAA.NS": {"company": "AAA", "industry": "IT", "isin": "INE000A01010", "series": "EQ"}}}}}
    assert si.age_reason(stamp, T0) == reason
    decision = si.resolve("AAA.NS", data, T0)
    assert (decision["status"] == "verified") is (reason is None)
    if reason:
        assert decision["reason"] == reason
    it = next(r for r in si.health(data, T0)["rows"] if r["name"] == "IT")
    assert it["usable"] is (reason is None)


def test_where_the_lists_came_from_is_told_apart(monkeypatch):
    stored = {"schema": 1, "sources": {}}
    monkeypatch.setattr(si, "_reader", lambda: stored)
    assert si.read_snapshot() == (stored, "stored") and si.snapshot() is stored
    monkeypatch.setattr(si, "_reader", lambda: None)
    data, where = si.read_snapshot()
    assert where == "seed" and len(data["sources"]) == 14

    def down():
        raise RuntimeError("store down")
    monkeypatch.setattr(si, "_reader", down)
    data, where = si.read_snapshot()
    assert where == "store_unreadable" and len(data["sources"]) == 14      # still falls back, and says why


def test_health_survives_any_stored_shape(monkeypatch):
    monkeypatch.setattr(si, "FILES", {"IT": "a.csv", "Cement": "c.csv"})
    monkeypatch.setattr(si, "URLS", {"IT": "it", "Cement": "cement"})
    info = si.health({"schema": 1, "sources": {"IT": {"observed_at": T0.isoformat(), "count": 10}}}, T1)
    assert info["failing"] == [] and info["never_observed"] == ["Cement"] and info["usable"] == 1
    for junk in (None, {}, [], "x", {"sources": [], "attempts": "no"},
                 {"sources": {"IT": "text"}, "attempts": {"IT": 7}}):
        out = si.health(junk, T1)
        assert out["total"] == 2 and out["failing"] == [] and out["usable"] == 0
