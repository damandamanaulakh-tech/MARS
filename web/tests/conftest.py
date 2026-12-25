"""Web tests must never hit the network: quote lookups return empty
instantly (pages then render with entry-price fallback marks)."""

import os

import pytest

# The startup catchup-scan (scheduler.py) must never fire inside a test
# run — it would launch a real multi-mode network scan mid-suite.
os.environ.setdefault("SB_DISABLE_CATCHUP", "1")
# 2026-10-22: the app scheduler is BUILT but never STARTED under tests — a
# CI run crossing 09:20 IST had the real rotation cron fire mid-suite.
os.environ.setdefault("SB_SCHEDULER_NO_START", "1")

# The login brute-force throttle (1s per attempt) would add minutes to the
# suite — hundreds of tests log in. Off under tests, on in production.
os.environ.setdefault("SB_LOGIN_DELAY_SEC", "0")

# The market-hours trade gate (owner order 2026-09-10) would block every
# trading test that happens to run outside 09:15-15:30 IST — i.e. most CI
# runs. Off under tests, ON in production; test_market_hours.py pins that the
# production default is gated and that this variable is nowhere in render.yaml.
os.environ.setdefault("SB_IGNORE_MARKET_HOURS", "1")
os.environ.setdefault("SB_CHAIN_PACE_S", "0")      # no sleeps between chain names in tests
os.environ.setdefault("SB_SKIP_UPSTOX_PREFLIGHT", "1")  # tests never GET Upstox's dialog
# Corporate actions (owner order 2026-10-21): no NSE fetch before the
# ex-date adjuster and no pacing sleeps in tests; production fetches the
# held names once a day before it (test_corporate_actions_jobs pins both).
os.environ.setdefault("SB_CA_FETCH_ON_APPLY", "0")
os.environ.setdefault("SB_CA_FETCH_PACE_S", "0")
# Den §12 guards (2026-10-15): the memory ceiling reads THIS process's
# resident memory — a full test run sits far above the live box's 380 MiB,
# so every §12 row would read "not computed"; and the 20 s time budget
# would make a slow CI box skip rows. Both off under tests, ON in
# production; test_den_chain_cost_2026_10_15.py sets them explicitly and
# pins the production defaults and that neither variable is in render.yaml.
os.environ.setdefault("SB_DEN_CHAIN_RSS_CEILING_MB", "0")
os.environ.setdefault("SB_DEN_CHAIN_BUDGET_S", "0")

# 26 Dec 2026: the memory watcher keeps the real thread class it finds when it
# loads. Several tests replace `threading.Thread` with one that runs on the
# spot; the first of them to load the watcher made it keep that one, and it then
# waited for itself for ever. Which test came first depended on the order.
import web.job_memory  # noqa: E402, F401


@pytest.fixture(autouse=True)
def _fresh_rotation_progress(monkeypatch):
    """Each test has its own daily job state, even with the shared app book.

    A completed rotation from another test must not suppress this test's
    scheduler work. Recovery tests seed their own partial/completed state.
    """
    from web import state
    monkeypatch.setattr(state.portfolio(), "rotation_report", {})
    monkeypatch.setattr(state.portfolio(), "save_error", None)  # a save another test's database refused: it would pause this test's buys
    monkeypatch.setitem(state.SETTINGS_READ, "ok", True)        # a start-up run by another test
    monkeypatch.setitem(state.INTRADAY_TAP, "want", None)
    from web import new_strategy
    monkeypatch.setattr(new_strategy, "UNSAVED", {"on": False, "watch": 0.0, "n": 0})   # a change another test's database did not confirm


@pytest.fixture(autouse=True)
def _fresh_den_chain_rows():
    """§12 keeps computed rows for 30 min per process — one test's row must
    never be served to the next (fixtures differ, the ticker may not)."""
    try:
        from web import valuation_chain_view as cv, valuation_view as vv
        cv.clear_row_cache()
        vv.clear_series_cache()
        # VALFIX batch 3: the day's sector totals and the remap list are kept
        # per process too — one test's copy must not hide the next one's reads
        from web import valuation_market_view as mv
        mv.clear_caches()
    except Exception:                                   # noqa: BLE001
        pass
    yield


@pytest.fixture(autouse=True)
def _no_network_quotes(monkeypatch):
    monkeypatch.setattr(
        "trading.quote_router.fetch_quotes",
        lambda tickers, upstox_client=None: {},
    )


class _UpstoxNoNetwork:
    """Audit T-2 (2026-10-02): a web test reached the LIVE Upstox option
    endpoint (401 in the log) — an earlier test leaves the engine "logged
    in" with a fake token, and run_trigger_layer then ran the real chain
    snapshot. The Upstox client's own HTTP calls are blocked for every web
    test; a test that needs them mocks `trading.brokers.upstox.httpx.get`
    itself (monkeypatching over this) or hands the engine a fake broker."""

    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    def _blocked(self, *a, **k):
        raise self._real.ConnectError("network blocked in tests (audit T-2)")

    get = _blocked
    post = _blocked


@pytest.fixture(autouse=True)
def _no_upstox_network(monkeypatch):
    import httpx
    import trading.brokers.upstox as up
    monkeypatch.setattr(up, "httpx", _UpstoxNoNetwork(httpx))


@pytest.fixture(autouse=True)
def _no_stock_list_download(monkeypatch):
    """Row D28: a restart catch-up fetches the day's stock list unless this
    process has it. No test may download it: it would write today's NSE list
    over the committed file."""
    import trading.universe_refresh as ur
    from web import universe_store

    def refused(*a, **k):
        raise RuntimeError("no stock-list download in tests")
    monkeypatch.setattr(ur, "fetch_master_text", refused)
    monkeypatch.setattr(universe_store, "STATUS", {"day": universe_store._today(), "source": "test", "kept": None, "partial": False})


@pytest.fixture(autouse=True)
def _no_nse_or_candle_network(monkeypatch):
    """2026-10-21: the NSE corporate-action API and the trade audit's v3
    candle GETs are network calls; a web test that needs them injects a
    fetcher. Blocked here = an honest "fetch failed", never a live GET."""
    import trading.corporate_actions as tca
    monkeypatch.setattr(tca, "_nse_get", lambda url, timeout=None: None)
    # row S7: the market-wide list and its ask are process-wide; no test may
    # inherit another's
    monkeypatch.setattr(tca, "_WINDOW", {})
    monkeypatch.setattr(tca, "_SHARE_LOG", {})
    try:
        from web import scheduler
        monkeypatch.setattr(scheduler, "_CA_WINDOW_LAST", {})
    except Exception:                                   # noqa: BLE001
        pass
    try:
        from web import trade_audit as ta
        monkeypatch.setattr(ta, "_get_json", lambda url: None)
    except Exception:                                   # noqa: BLE001
        pass


#: Every network fetcher in trading.macro_feeds that raises when blocked.
MACRO_FEED_FETCHERS = ("fetch_fred", "fetch_nse_all_indices", "fetch_rbi_home", "fetch_cpi")


def _macro_feed_blocked(*a, **k):
    raise ConnectionError("network blocked in tests (macro feeds)")


@pytest.fixture(autouse=True)
def _no_macro_feed_network(monkeypatch):
    """VALFIX batch 3 (2026-10-21): the 09:20 and 15:35 jobs now also pull
    FRED and NSE allIndices, and a job test that sets db.is_connected True
    (test_morning_topup …) would reach them — and batch 2's RBI pages —
    over the real network. Every network fetcher in trading.macro_feeds is
    blocked for every web test; a test that needs one stubs it itself
    (monkeypatching over this, as the macro-feed job tests do)."""
    import trading.macro_feeds as mf
    # a renamed or removed fetcher must FAIL here, never go unguarded
    # (review 2026-10-21: `hasattr` used to skip a missing name silently)
    missing = [n for n in MACRO_FEED_FETCHERS + ("fetch_gsec_list",) if not hasattr(mf, n)]
    if missing:
        pytest.fail(f"trading.macro_feeds lost {', '.join(missing)} — guard its renamed "
                    "network fetcher(s) in web/tests/conftest.py")
    for name in MACRO_FEED_FETCHERS:
        monkeypatch.setattr(mf, name, _macro_feed_blocked)
    # this one never raises: an unreachable RBI page = the committed table
    monkeypatch.setattr(mf, "fetch_gsec_list", lambda timeout=30.0: (
        mf.reference_securities(), "committed table (network blocked in tests)"))
