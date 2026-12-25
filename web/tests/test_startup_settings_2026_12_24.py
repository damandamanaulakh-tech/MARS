"""NEW-48 (24 Dec 2026): one refused read of the settings at a start-up must never carry an
old one-time order out again (the order of 30 July stores a capital of Rs 50 lakh), and
nothing new is bought before the owner's own settings are in use.

A whole start-up runs here (state._bootstrap) on a database stand-in that refuses the
reads it is told to refuse."""
from copy import deepcopy
from dataclasses import fields
from datetime import datetime
from types import SimpleNamespace

import pytest

from trading import category_budget as cb
from trading.config import Config
from trading.paper import Portfolio
from web import db, push_ntfy, scheduler, state
from web.tests.test_restated_reason_2026_12_15 import _owner

MARKS = ("capital_order_2026_07_30_v2", "fixed_size_order_2026_08_04", "exit_order_2026_08_24", "ocean_order_2026_08_26", "breadth_band_2026_09_09",
         "owner_batch_2026_09_10", "slab_restore_2026_10_04", state.POSITION_CEILING_MARKER, state.PRE_MARS_MARKER, state.INTRADAY_OFF_MARKER, state.OCEAN_RESERVE_MARKER,
         state.DAILY_KILL_OFF_MARKER, state.DRAWDOWN_DEEP_OFF_MARKER, state.BOOK_TRUE_UP_MARKER)
OWN = {"starting_capital": 6e7, "max_position_pct": .031, "sizing_mode": "fixed", "ocean_enabled": False, "intraday_entries_enabled": True, "max_positions": 80, "budget_share_swing": .30,
       "budget_share_short": .18, cb.OWNER_ALLOCATION_MARKER: True, "ocean_reserve_pct": .04, "breadth_block_low": .35, "daily_kill_switch_enabled": False,
       "drawdown_deep_steps_enabled": False, "intraday_refresh_minutes": 15, "custom_universe": ["TCS.NS", "INFY.NS"], "disable_exits": True, "mode": "swing",
       "preset_overrides": {"swing": {"min_score_to_enter": 71.0}, "nifty200_momentum": {"take_profit_pct": .25}}}


class Docs:
    """One collection: documents by id, and what it refuses to read: "all", a document's id,
    (id, n) = the n-th read of it, or n = the n-th read of any."""

    def __init__(self, docs, refuse=()):
        self.docs, self.refuse, self.reads, self.of = docs, set(refuse), 0, {}

    def find_one(self, where, *a, **k):
        self.reads += 1
        who = where["_id"]
        self.of[who] = self.of.get(who, 0) + 1
        if self.refuse & {"all", who, self.reads, (who, self.of[who])}:
            raise RuntimeError("refused")
        return deepcopy(self.docs.get(where["_id"]))

    def update_one(self, where, change, upsert=False):
        doc = self.docs.setdefault(where["_id"], {})
        doc.update(deepcopy(change.get("$set", {})))
        for k in change.get("$unset", {}):
            doc.pop(k, None)
        return SimpleNamespace(acknowledged=True)

    def replace_one(self, where, doc, upsert=False):
        self.docs[where["_id"]] = deepcopy(doc)
        return SimpleNamespace(acknowledged=True)


@pytest.fixture
def boot(monkeypatch, tmp_path):
    """boot(refuse=…) starts the app on the owner's stored settings."""
    monkeypatch.setenv("MONGO_URL", "mongodb://stand.in")
    for name, value in (("_CONNECTED", True), ("LAST_WRITE_ERROR", None), ("LAST_WRITE_ERROR_AT", None), ("LAST_PORTFOLIO_SAVE_AT", None), ("_RECOVERED_PENDING", False), ("_BOOT_DEGRADED", False)):
        monkeypatch.setattr(db, name, value)
    for name in ("_CFG", "_PORTFOLIO", "_ENGINE"):
        monkeypatch.setattr(state, name, None)
    monkeypatch.setattr(db, "closed_history_policy", lambda: {})
    monkeypatch.setattr(state, "_attach_broker_if_persisted", lambda: None)
    monkeypatch.setattr("time.sleep", lambda s: None)
    real = Config

    def config(*a, **k):
        c = real(*a, **k)
        c.state_dir = str(tmp_path)
        return c
    monkeypatch.setattr(state, "Config", config)
    book = {"cash": 5.5e7, "capital_base": 6e7, "positions": {}, "trades": [], "decision_journal": [], "equity_history": []}

    def start(refuse=(), own=OWN, marks=MARKS, up=True):
        settings = Docs({"default": deepcopy(own), "migrations": {m: True for m in marks}}, refuse)
        books = Docs({"default": deepcopy(book)})
        monkeypatch.setattr(db, "_DB", SimpleNamespace(settings=settings, portfolio=books, portfolio_archive=books, positions_open=books))
        monkeypatch.setattr(db, "_CONNECTED", up)
        state._bootstrap()
        return settings
    return start


def everything():
    return {f.name: getattr(state._CFG, f.name) for f in fields(Config)}


def in_use():
    c = state._CFG
    return {k: getattr(c, k) for k in ("starting_capital", "max_position_pct", "sizing_mode", "ocean_enabled", "intraday_entries_enabled", "budget_share_swing", "budget_share_short", "ocean_reserve_pct",
                                       "breadth_block_low", "daily_kill_switch_enabled", "drawdown_deep_steps_enabled", "intraday_refresh_minutes", "custom_universe", "min_score_to_enter", "disable_exits", "mode")}


def test_a_good_start_uses_the_stored_settings_and_writes_none_of_them(boot):
    s = boot()
    got = in_use()
    assert got == {**{k: v for k, v in OWN.items() if k in got}, "custom_universe": ("TCS.NS", "INFY.NS"), "min_score_to_enter": 71.0, "disable_exits": False}
    assert s.docs["default"] == OWN and s.docs["migrations"] == {m: True for m in MARKS} and state._PORTFOLIO.cash == 5.5e7
    assert state.SETTINGS_READ["ok"] and state._PORTFOLIO.entry_block_reason() is None


@pytest.mark.parametrize("n", range(1, 13))
def test_one_refused_read_changes_nothing_that_is_stored(boot, n):
    """Before: a refused read of the one-time record stored a capital of Rs 50 lakh, a fixed
    ticket, or took the Ocean switch and the capital away, for good."""
    good = boot()
    want, reads = in_use(), good.reads
    state._CFG = state._PORTFOLIO = state._ENGINE = None
    s = boot(refuse=[n])
    assert s.docs["default"] == OWN and s.docs["migrations"] == {m: True for m in MARKS}
    assert in_use() == want and state._PORTFOLIO.cash == 5.5e7 and state._PORTFOLIO.capital_base == 6e7
    assert state._PORTFOLIO.entry_block_reason() is None and 8 <= reads <= 12                                 # every one of them refused in turn above


def test_a_start_asks_for_the_record_of_the_steps_twice_not_once_a_step(boot):
    """Fourteen reads of up to 20 seconds each held the start, and a late reading every exit
    check, for minutes."""
    s = boot()
    assert s.of["migrations"] <= 4                                                  # the settings' steps, the book's steps, the true-up and the archive
    s = boot(refuse=["all"])
    s.refuse, s.of = {"migrations"}, {}
    assert state.settings_ready() is True and s.of["migrations"] == 2 and s.docs["default"] == OWN


def test_the_settings_are_asked_for_three_times(boot):
    s = boot(refuse=[("default", 1), ("default", 2)])
    assert state.SETTINGS_READ["ok"] and in_use()["max_position_pct"] == .031 and s.docs["default"] == OWN


def test_with_every_read_refused_nothing_is_stored_and_nothing_is_bought(boot):
    s = boot(refuse=["all"])
    p, c = state._PORTFOLIO, state._CFG
    assert s.docs["default"] == OWN and s.docs["migrations"] == {m: True for m in MARKS}
    assert p.cash == 5.5e7 and p.capital_base == 6e7 and not [e for e in p.decision_journal if e["action"].startswith("CAPITAL")]
    assert p.entry_block_reason() == "settings_not_read" and state.db_status()["settings_read"] is False
    # what the owner has ordered off stays off for this run, exits stay on
    assert c.intraday_entries_enabled is False and c.daily_kill_switch_enabled is False and c.drawdown_deep_steps_enabled is False and c.ocean_reserve_pct == .05 and c.disable_exits is False
    with pytest.raises(ValueError, match="settings_not_read"):
        state._ENGINE._check_entry_persistence()
    assert "stored settings" in p.decision_journal[-1]["why"]


def test_the_settings_are_put_to_use_as_soon_as_they_can_be_read(boot):
    boot()
    want = in_use()
    state._CFG = state._PORTFOLIO = state._ENGINE = None
    s = boot(refuse=["all"])
    assert state.settings_ready() is False and scheduler._degraded_halt("09:20") is True
    line = next(e for e in reversed(state._PORTFOLIO.decision_journal) if e["action"] == "SETTINGS_UNREAD")
    assert line["action"] == "SETTINGS_UNREAD" and "Stops and other sales go on" in line["why"] and len(line["reason"]) <= 60
    n = len(state._PORTFOLIO.decision_journal)
    assert scheduler._degraded_halt("09:25") is True and len(state._PORTFOLIO.decision_journal) == n          # one line a day
    state.SETTINGS_READ["said"] = "2026-12-01"
    assert scheduler._degraded_halt("14:30") is True and len(state._PORTFOLIO.decision_journal) == n + 1      # and one the next day
    s.refuse = set()
    scheduler._portfolio_save_retry()                                                                         # the minute job
    assert state.SETTINGS_READ["ok"] and in_use() == want and s.docs["default"] == OWN
    p = state._PORTFOLIO
    assert p.cash == 5.5e7 and p.capital_base == 6e7 and p.entry_block_reason() is None and p.decision_journal[-1]["action"] == "SETTINGS_READ"
    assert scheduler._degraded_halt("09:30") is False
    assert {"SETTINGS_UNREAD", "SETTINGS_READ"} <= set(push_ntfy.PUSH_ACTIONS)


@pytest.mark.parametrize("gone", [(), ("ocean_reserve_pct", "ocean_max_positions"), ("intraday_entries_enabled",), (cb.OWNER_ALLOCATION_MARKER,), ("daily_kill_switch_enabled", "drawdown_deep_steps_enabled"), ("mode",)])
def test_a_late_reading_ends_as_a_normal_start(boot, gone):
    """Whatever the stored document holds or lacks, field by field."""
    own = {k: v for k, v in {**OWN, "ocean_max_positions": 11}.items() if k not in gone}
    good = boot(own=own)
    want, stored = everything(), deepcopy(good.docs)
    state._CFG = state._PORTFOLIO = state._ENGINE = None
    s = boot(refuse=["all"], own=own)
    s.refuse = set()
    assert state.settings_ready() is True and everything() == want and s.docs == stored


def test_no_old_order_is_carried_out_on_settings_that_were_not_read(boot):
    """The settings refused, then the marker record readable and without its first marker."""
    s = boot(refuse=["default"], marks=[m for m in MARKS if m != "capital_order_2026_07_30_v2"])
    assert state.SETTINGS_READ["ok"] is False and s.docs["default"] == OWN and state._PORTFOLIO.cash == 5.5e7


def test_a_stock_list_the_database_refused_stays_in_use(boot, monkeypatch):
    s = boot(refuse=["all"])
    s.refuse = set()
    state._CFG.custom_universe = ("NEW.NS",)
    monkeypatch.setitem(state.UNIVERSE_UNSAVED, "on", True)
    assert state.settings_ready() is True and state._CFG.custom_universe == ("NEW.NS",) and state.UNIVERSE_UNSAVED["on"] is True and state._CFG.max_position_pct == .031


def test_a_late_reading_that_fails_half_way_is_done_again(boot, monkeypatch):
    s = boot(refuse=["all"])
    s.refuse = set()
    real = state._settle_book
    monkeypatch.setattr(state, "_settle_book", lambda c, p: 1 / 0)
    assert state.settings_ready() is False and state._PORTFOLIO.entry_block_reason() == "settings_not_read"
    monkeypatch.setattr(state, "_settle_book", real)
    assert state.settings_ready() is True and not state.UNIVERSE_LOCK.locked()


def test_a_reading_another_pass_finished_meanwhile_is_not_done_twice(boot, monkeypatch):
    s = boot(refuse=["all"])
    s.refuse = set()
    find = s.find_one

    def other(where, *a, **k):
        if not state.SETTINGS_READ["ok"]:
            state.SETTINGS_READ["ok"], state._CFG.max_position_pct = True, .02       # read, and changed by the owner since
        return find(where, *a, **k)
    monkeypatch.setattr(s, "find_one", other)
    assert state.settings_ready() is True and state._CFG.max_position_pct == .02


def test_nobody_is_told_ready_before_every_value_is_in(boot, monkeypatch):
    """A page that asks without the lock, while the values are being put to use, would test a
    limit on the app's own floors, or let a scan buy by them."""
    import threading
    s = boot(refuse=["all"])
    s.refuse = set()
    seen, real = [], state._settle_book

    def halfway(c, p):
        t = threading.Thread(target=lambda: seen.append((state.settings_ready(), state.buying_block(), state.SETTINGS_READ["ok"])))
        t.start(); t.join(10)
        return real(c, p)
    monkeypatch.setattr(state, "_settle_book", halfway)
    assert state.settings_ready() is True and seen == [(False, "settings_not_read", False)] and state.buying_block() is None
    assert state.SETTINGS_READ["settling"] is False and in_use()["max_position_pct"] == .031
    s = boot(refuse=["all"])
    s.refuse = set()
    monkeypatch.setattr(state, "_settle_book", lambda c, p: 1 / 0)
    assert state.settings_ready() is False and state.SETTINGS_READ["settling"] is False                    # a fault halfway leaves no half-open door


def test_a_settings_save_that_never_answers_is_given_up(boot, monkeypatch):
    """Undo, "Yes, use this" and every Settings save write under the lock an exit check needs."""
    from contextlib import contextmanager

    from web.routes import settings_routes as SR
    boot()
    inside, order = [], []

    @contextmanager
    def bounded(label=""):
        inside.append(label)
        try:
            yield
        finally:
            inside.pop()
    monkeypatch.setattr(db, "bounded", bounded)
    monkeypatch.setattr(db, "mongo_expected", lambda: True)
    save, load = db.save_settings, db.load_settings
    monkeypatch.setattr(db, "save_settings", lambda *a, **k: order.append(("save", tuple(inside))) or save(*a, **k))
    monkeypatch.setattr(db, "load_settings", lambda *a, **k: order.append(("load", tuple(inside))) or load(*a, **k))
    assert SR._settings_stored({"max_position_pct": .029}) is True
    assert order == [("save", ("settings save",)), ("load", ("settings save",))] and db.LOCKED_PATH_TIMEOUT_S <= 20


def test_asking_rebuilds_a_lost_link_first(boot, monkeypatch):
    s = boot(refuse=["all"])
    s.refuse = set()
    monkeypatch.setattr(db, "_CONNECTED", False)
    monkeypatch.setattr(db, "is_connected", lambda: monkeypatch.setattr(db, "_CONNECTED", True) or True)
    assert state.settings_ready() is True


def test_a_weekly_rebuild_that_holds_the_list_is_not_run_over(boot, monkeypatch):
    s = boot(refuse=["all"])
    s.refuse = set()
    let_go = []
    monkeypatch.setattr(state, "UNIVERSE_LOCK", SimpleNamespace(acquire=lambda timeout=0: False, release=lambda: let_go.append(1)))
    assert state.settings_ready() is False and not let_go


def test_the_exit_checks_take_the_owners_interval_late_too(boot, monkeypatch):
    from apscheduler.schedulers.background import BackgroundScheduler
    s = boot(refuse=["all"])
    sched = BackgroundScheduler(timezone="Asia/Kolkata")
    monkeypatch.setattr(scheduler, "_SCHED", sched)
    scheduler.place_exit_checks()
    minutes = lambda: {j.id: str(j.trigger.fields[6]) for j in sched.get_jobs()}
    late = {"close_check_catchup": "23,27"}                  # row U18: two late looks, at any interval
    assert minutes() == {"session_refresh": "*/30", "session_refresh_1520": "20", **late}
    s.refuse = set()
    assert state.settings_ready() is True and minutes() == {"session_refresh": "*/15", "session_refresh_1520": "20", **late}
    state._CFG.intraday_refresh_minutes = 10
    scheduler.place_exit_checks()
    assert minutes() == {"session_refresh": "*/10", **late}                         # 15:20 is one of its own slots
    sched.remove_all_jobs()
    monkeypatch.setenv("DAILY_SCHEDULER", "0")
    scheduler.place_exit_checks()
    assert minutes() == {}                                                          # the owner's switch for the daily jobs


def test_a_database_that_does_not_answer_holds_no_exit_check_up(boot, monkeypatch):
    """Asked outside the lock an exit check needs; taken only to put the answer to use."""
    from contextlib import contextmanager
    from trading import modes
    from web import universe_store
    s, real, held, seen = boot(refuse=["all"]), modes.holding_mode_lock, [0], []

    @contextmanager
    def lock(timeout=None):
        with real(timeout=timeout):
            held[0] += 1
            try:
                yield
            finally:
                held[0] -= 1
    monkeypatch.setattr(modes, "holding_mode_lock", lock)
    find = s.find_one
    monkeypatch.setattr(s, "find_one", lambda where, *a, **k: seen.append((where["_id"], held[0])) or find(where, *a, **k))
    monkeypatch.setattr(state, "heal_after_reconnect", lambda: None)
    scheduler._portfolio_save_retry()
    assert seen == [("default", 0)] and state.SETTINGS_READ["ok"] is False          # refused: the lock was never held for it, nor the list asked for as well
    s.refuse = {universe_store.DOC}
    seen.clear()
    scheduler._portfolio_save_retry()
    assert seen[0] == ("default", 0) and ("default", 1) in seen and seen[-1] == (universe_store.DOC, 0) and universe_store.STATUS["unread"] is True


def test_an_off_tap_while_the_app_is_off_already_stands_too(boot):
    """The stored value was ON, the app ran on OFF until it was read: "already off" was said,
    nothing was stored, and the late reading switched Intraday buying on."""
    from web.routes import settings_routes
    s = boot(refuse=["all"], own={**OWN, "intraday_entries_enabled": True})
    state._CFG.intraday_entries_enabled = False
    assert settings_routes.set_intraday_entries(False, "Dashboard") == "off_not_saved"
    s.refuse = set()
    assert state.settings_ready() is True and state._CFG.intraday_entries_enabled is False
    assert settings_routes.set_intraday_entries(False, "Dashboard") == "already_off"


def test_a_tap_after_the_old_value_was_taken_stands(boot, monkeypatch):
    from web.routes import settings_routes
    s = boot(refuse=["all"], own={**OWN, "intraday_entries_enabled": True})
    s.refuse = set()
    real = state._settle

    def slow(cfg, stored):
        real(cfg, stored)
        settings_routes.set_intraday_entries(False, "Dashboard")
    monkeypatch.setattr(state, "_settle", slow)
    assert state.settings_ready() is True and state._CFG.intraday_entries_enabled is False


def test_an_intraday_tap_beside_a_late_reading_stands(boot, monkeypatch):
    """The reading holds the old document when the tap comes."""
    from threading import Thread
    from web.routes import settings_routes
    s = boot(refuse=["all"])
    s.refuse = set()
    real, tap = state._settle, []

    def slow(cfg, stored):
        tap.append(Thread(target=lambda: tap.append(settings_routes.set_intraday_entries(False, "Dashboard"))))
        tap[0].start()
        tap[0].join(.3)
        real(cfg, stored)
    state._CFG.intraday_entries_enabled = True
    monkeypatch.setattr(state, "_settle", slow)
    assert state.settings_ready() is True
    tap[0].join(10)
    assert state._CFG.intraday_entries_enabled is False and s.docs["default"]["intraday_entries_enabled"] is False and tap[1] == "off"


def test_a_stock_list_not_read_at_the_start_is_asked_for_again(boot, monkeypatch):
    from web import universe_store
    asked = []
    s = boot(refuse=["all"])
    assert universe_store.STATUS["unread"] is True
    s.refuse = set()
    monkeypatch.setattr(universe_store, "restore", lambda: asked.append(1))
    scheduler._portfolio_save_retry()
    assert asked == [1]
    monkeypatch.setitem(universe_store.STATUS, "unread", False)
    scheduler._portfolio_save_retry()
    assert asked == [1]


def test_a_list_fetched_meanwhile_is_not_replaced_by_the_kept_one(boot, monkeypatch):
    from web import universe_store
    s = boot(refuse=["all"])
    s.refuse = set()
    s.docs[universe_store.DOC] = {"day": "2026-12-24", "z": "x"}
    find = s.find_one

    def fetched(where, *a, **k):
        universe_store.STATUS.update(unread=False, source="fetched")
        return find(where, *a, **k)
    monkeypatch.setattr(s, "find_one", fetched)
    monkeypatch.setattr(universe_store.zlib, "decompress", lambda b: pytest.fail("the kept list was unpacked"))
    s.docs[universe_store.DOC]["z"] = "eA=="
    assert universe_store.restore() is False and universe_store.STATUS["source"] == "fetched" and universe_store.STATUS["unread"] is False


def test_lines_that_only_say_the_database_was_away_make_no_book_the_newer_one():
    """Written into a week-old local book at the start, the line made it newer than the
    stored one, and the old book was kept."""
    old = [{"ts": "2026-12-17T09:00:00", "action": "BUY"}]
    away = [{"ts": "2026-12-24T03:30:00", "action": a} for a in ("SETTINGS_UNREAD", "SETTINGS_READ", "MONGO_OFFLINE_HALT")]
    assert state._book_activity_ts(old + away) == state._book_activity_ts(old) and state._book_activity_ts(away) is None
    assert state._book_activity_ts(old + [{"ts": "2026-12-23T03:30:00", "action": "RISK_DAY_ROLL"}]).day == 23


def test_a_daily_loss_stop_of_today_survives_a_start_that_could_not_ask(boot):
    s = boot(refuse=["all"], own={**OWN, "daily_kill_switch_enabled": True})
    state._PORTFOLIO.risk_day_killed = True
    assert state._migrate_daily_kill_off(state._CFG, state._PORTFOLIO) is False and state._CFG.daily_kill_switch_enabled is False
    s.refuse = set()
    assert state.settings_ready() is True and state._CFG.daily_kill_switch_enabled is True and state._PORTFOLIO.risk_day_killed is True


def test_the_first_exit_check_of_the_day_is_made_without_the_rotation(boot, monkeypatch):
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a: True)
    checks = []
    monkeypatch.setattr(scheduler, "_session_refresh", lambda: checks.append(1))
    monkeypatch.setattr(scheduler, "_run_category_rotation", lambda *a, **k: 1 / 0)
    boot(refuse=["all"])
    scheduler._daily_multi_mode_scan()
    assert checks == [1]
    state.SETTINGS_READ["ok"] = True                                                 # another reason to halt: as before
    monkeypatch.setattr(scheduler, "_degraded_halt", lambda where: True)
    scheduler._daily_multi_mode_scan()
    assert checks == [1]


def test_a_strategy_batch_says_why_it_does_not_start(boot, monkeypatch):
    from web import strategy_batch as sb
    boot(refuse=["all"])
    monkeypatch.setattr(sb, "_valid_id", lambda i: True)
    monkeypatch.setattr(sb, "_today_ist", lambda: "2026-12-24")
    monkeypatch.setattr(sb, "_session_open", lambda: True)
    got = sb.start(state._ENGINE, "owner", "2026-12-24:x")
    assert got["status"] == "save_failed" and "stored settings are not read yet" in got["reason"]


def test_a_stored_capital_reaches_the_book_with_the_late_reading(boot):
    s = boot(refuse=["all"], own={**OWN, "starting_capital": 7e7})
    assert state._PORTFOLIO.cash == 5.5e7
    s.refuse = set()
    assert state.settings_ready() is True and state._PORTFOLIO.cash == 6.5e7 and state._PORTFOLIO.capital_base == 7e7


def test_a_database_that_is_down_at_the_start_and_back_later(boot, monkeypatch):
    boot()
    want = in_use()
    state._CFG = state._PORTFOLIO = state._ENGINE = None
    monkeypatch.setattr(db, "ensure_connected", lambda *a, **k: False)
    monkeypatch.setattr(db, "_BOOT_DEGRADED", True)
    s = boot(up=False)
    assert state._PORTFOLIO.entry_block_reason() == "portfolio_save_unavailable" or state._PORTFOLIO.save_error
    assert s.docs["default"] == OWN
    monkeypatch.setattr(db, "_CONNECTED", True)
    monkeypatch.setattr(db, "_RECOVERED_PENDING", True)
    assert state.settings_ready() is False                                                                    # the book comes back first
    scheduler._portfolio_save_retry()
    assert in_use() == want and state._PORTFOLIO.cash == 5.5e7 and state._PORTFOLIO.capital_base == 6e7 and s.docs["default"] == OWN
    assert not [e for e in state._PORTFOLIO.decision_journal if e["action"].startswith("CAPITAL")]
    assert scheduler._degraded_halt("09:20") is False


def test_a_new_database_is_set_up_once_and_buys(boot):
    s = boot(own={}, marks=())
    assert state.SETTINGS_READ["ok"] and set(MARKS) - {state.PRE_MARS_MARKER, state.BOOK_TRUE_UP_MARKER} <= set(s.docs["migrations"])
    assert state._CFG.starting_capital == 5e7 and state._CFG.sizing_mode == "slab" and s.docs["default"][cb.OWNER_ALLOCATION_MARKER] is True


def test_an_unread_marker_is_not_never(monkeypatch):
    def refuse(doc_id="default"):
        raise RuntimeError("refused")
    monkeypatch.setattr(db, "load_settings_strict", refuse)
    monkeypatch.setattr(db, "is_connected", lambda: True)
    assert state.step_due("x") is None
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": {"x": True})
    assert state.step_due("x") is False and state.step_due("y") is True
    monkeypatch.setattr(db, "is_connected", lambda: False)
    monkeypatch.setattr(db, "mongo_expected", lambda: False)
    assert state.step_due("x") is True                                                                        # a run without a database


def test_an_unread_record_moves_no_trades_and_relabels_none(monkeypatch):
    def refuse(doc_id="default"):
        raise RuntimeError("refused")
    monkeypatch.setattr(db, "load_settings_strict", refuse)
    monkeypatch.setattr(db, "load_settings", lambda doc_id="default": {})
    monkeypatch.setattr(db, "is_connected", lambda: True)
    asked = []
    for name in ("archive_trades", "archive_journal", "count_pre_mars", "find_journal_archive_lines"):
        monkeypatch.setattr(db, name, lambda *a, **k: asked.append(1) or [])
    monkeypatch.setattr(scheduler, "_retry_restated_relabel", lambda attempt: True)
    p = Portfolio.fresh(Config())
    p.decision_journal.append({"ts": "2026-08-01T04:00:00", "action": "BUY"})
    assert state._migrate_archive_pre_mars(p) == {"trades": 0, "journal": 0, "done": False} and scheduler.restated_reason_relabel()["status"] == "record_unread" and not asked


def test_the_settings_wait_for_a_running_pass(boot):
    from threading import Thread
    from trading.modes import MODE_LOCK
    s = boot(refuse=["all"])
    s.refuse = set()
    got = []
    with MODE_LOCK:
        t = Thread(target=lambda: got.append(state.settings_ready()))
        t.start(), t.join(5)
    assert got == [False] and state._CFG.max_position_pct == .025
    assert state.settings_ready() is True and state._CFG.max_position_pct == .031


def test_a_page_opened_before_they_were_read_cannot_be_saved_over_them(monkeypatch):
    calls = []
    monkeypatch.setattr(db, "save_settings", lambda *a, **k: calls.append(a) or True)
    c = _owner()
    assert 'name="settings_read" value="1"' in c.get("/den").text
    was = state.cfg().max_position_pct
    r = c.post("/settings", data={"settings_read": "0", "max_position_pct": "4"}, follow_redirects=False)
    assert r.headers["location"] == "/settings?saved=unread" and not calls and state.cfg().max_position_pct == was
    monkeypatch.setitem(state.SETTINGS_READ, "ok", False)
    r = c.post("/settings", data={"settings_read": "1", "max_position_pct": "4"}, follow_redirects=False)
    assert r.headers["location"] == "/settings?saved=unread" and state.cfg().max_position_pct == was
    assert c.post("/settings/reset", follow_redirects=False).headers["location"] == "/settings?saved=unread" and not calls        # the mode in use is not the owner's
    page = c.get("/den").text
    assert 'name="settings_read" value="0"' in page and "data-settings-own" in page and "data-settings-unread" in c.get("/settings?saved=unread").text
    assert "Your stored settings are not read yet" in c.get("/").text
    monkeypatch.setitem(state.SETTINGS_READ, "ok", True)
    assert "Your stored settings are not read yet" not in c.get("/").text


def test_a_try_that_could_not_buy_is_not_used_up(monkeypatch):
    from web import clock
    p = state.portfolio()
    # 25 Dec 2026: the fixed clock is set BEFORE "today" is read. The date owed was taken from the real
    # clock and the tick's "today" from the fixed one, so this test passed on 24 December only.
    now = datetime(2026, 12, 24, 10, 0, tzinfo=clock.IST if hasattr(clock, "IST") else None)
    monkeypatch.setattr(clock, "ist_now", lambda: now)
    monkeypatch.setattr(p, "rotation_report", {"daily_owed": {"date": clock.ist_today_iso()}})
    assert p.rotation_report["daily_owed"]["date"] == "2026-12-24"
    monkeypatch.setattr("trading.calendars.is_trading_day", lambda *a: True)
    monkeypatch.setattr("trading.calendars.is_market_open", lambda *a: True)
    monkeypatch.delenv("SB_DISABLE_CATCHUP", raising=False)
    monkeypatch.setattr(scheduler, "daily_enabled", lambda: True)
    ran = []
    monkeypatch.setattr(scheduler, "catchup_scan_if_missed", lambda *a, **k: ran.append(1))
    monkeypatch.setattr(scheduler, "_degraded_halt", lambda where: True)
    scheduler._rotation_resume_tick()
    assert not ran and not scheduler._resume_state(p).get("attempts")
    monkeypatch.setattr(scheduler, "_degraded_halt", lambda where: False)
    scheduler._rotation_resume_tick()
    assert scheduler._resume_state(p)["attempts"] == 1


def test_an_afternoon_try_that_could_not_buy_is_not_used_up(monkeypatch):
    from web import clock
    p, today = state.portfolio(), clock.ist_today_iso()
    report = {}
    monkeypatch.setattr(p, "rotation_report", report)
    ran = []
    monkeypatch.setattr(scheduler, "_deployment_topup_scan", lambda *a, **k: ran.append(1))
    monkeypatch.setattr(scheduler, "_degraded_halt", lambda where: ran.append(where) or True)
    scheduler._afternoon_catchup_tick(p, report, datetime(2026, 12, 24, 14, 40), today)
    assert ran == ["14:30 catch-up"] and "attempts" not in str(report)


# ---------------------------------------------------------------- a change is never built on a failed read --
@pytest.fixture
def refusing(monkeypatch):
    """A database that refuses every read of the settings and records every write."""
    monkeypatch.setenv("MONGO_URL", "mongodb://stand.in")
    docs = Docs({}, refuse=["all"])
    monkeypatch.setattr(db, "_CONNECTED", True)
    monkeypatch.setattr(db, "_DB", SimpleNamespace(settings=docs))
    return docs


def test_a_failed_read_never_looks_empty(refusing, monkeypatch):
    with pytest.raises(RuntimeError):
        db.load_settings_to_change("x")
    refusing.refuse = set()
    assert db.load_settings_to_change("x") == {}
    refusing.docs["x"] = {"a": 1}
    assert db.load_settings_to_change("x") == {"a": 1}
    refusing.refuse = {"all"}
    monkeypatch.setattr(db, "mongo_expected", lambda: False)
    assert db.load_settings_to_change("x") == {}                                    # a run without a database


def test_branches_inputs_targets_and_the_phones_topic_survive_a_refused_read(refusing, monkeypatch):
    from web import den_walk, valuation_chain_view as cv, valuation_market_view as mv, valuation_view as vv
    for store in (den_walk.LAST_BRANCHES, cv.LAST_INPUTS):
        monkeypatch.setattr(den_walk if store is den_walk.LAST_BRANCHES else cv, "LAST_BRANCHES" if store is den_walk.LAST_BRANCHES else "LAST_INPUTS", type(store)())
    monkeypatch.setattr(vv, "LAST", {"targets": {}, "assumptions": {}})
    monkeypatch.delenv("NTFY_TOPIC", raising=False)
    assert den_walk._read_branches() == ([], False)
    assert cv.save_input_row("TCS", {"a": 1}) == (False, cv.READ_FAILED) and cv.remove_input_row("TCS") is False
    assert mv._read_sector_fx() == ({}, False)
    ok, why = vv.save_target({"ticker": "TCS.NS", "target": 1.0}, {})
    assert ok is False and "nothing changed" in why and vv.clear_target("TCS.NS") is False
    push_ntfy.enable()
    assert refusing.docs == {}                                                      # nothing was written over anything


def test_old_lines_are_not_sent_to_the_phone_again(monkeypatch):
    monkeypatch.setattr(push_ntfy, "get_state", lambda: {"enabled": True, "topic": "t"})
    sent = []
    monkeypatch.setattr(push_ntfy, "send", lambda *a, **k: sent.append(a) or True)

    def refuse(doc_id="default"):
        raise RuntimeError("refused")
    monkeypatch.setattr(db, "load_settings_to_change", refuse)
    monkeypatch.setattr(state.portfolio(), "decision_journal", [{"ts": "2026-12-24T04:00:00", "action": "SETTINGS_UNREAD", "reason": "x"}])
    assert push_ntfy.push_journal_events() == 0 and not sent


# ---------------------------------------------------------------- what the owner is told --
def test_the_owners_buy_and_a_resting_order_say_why_they_wait(boot, monkeypatch):
    s = boot(refuse=["all"])
    p = state._PORTFOLIO
    assert [e["action"] for e in p.decision_journal if e["action"].startswith("SETTINGS")] == ["SETTINGS_UNREAD"]      # said at the start itself
    from trading import orders
    o = {"ticker": "TCS.NS", "status": "open", "limit": 100.0, "qty": 1}
    monkeypatch.setattr(orders, "_day_window_closed", lambda *a: False)
    orders._fill_locked(state._ENGINE, o, 99.0, "live_quote") if hasattr(orders, "_fill_locked") else None
    assert "not read yet" in o["note"] and o["status"] == "open" and not p.positions
    assert s.docs["default"] == OWN


def test_the_scan_page_knows_the_reason():
    html = _owner().get("/scan?error=settings_not_read").text
    assert "BUY not placed" in html and "has not handed over your stored settings" in html and "Scan failed" not in html


def test_the_scan_button_asks_first_and_without_the_lock(monkeypatch):
    from contextlib import contextmanager
    from trading import modes
    from web.routes import scan_routes
    seen = []

    @contextmanager
    def lock(timeout=None):
        seen.append("lock")
        yield
        seen.append("free")
    c = _owner()
    monkeypatch.setattr(modes, "holding_mode_lock", lock)
    monkeypatch.setattr(state, "settings_ready", lambda: seen.append("asked") or True)
    monkeypatch.setattr(state, "engine", lambda: SimpleNamespace(scan=lambda: seen.append("scan")))
    monkeypatch.setattr("trading.orders.process_open_orders", lambda eng: None)
    monkeypatch.setattr(scan_routes.threading, "Thread", lambda target, daemon: SimpleNamespace(start=target))
    c.post("/scan/run", follow_redirects=False)
    assert seen == ["asked", "lock", "scan", "free"]


@pytest.mark.parametrize("path, form, told", [
    ("/settings", {"mode": "swing"}, "saved=unsaved"), ("/settings/mode", {"mode": "swing"}, "saved=unsaved"), ("/settings/reset", {}, "saved=reset_unsaved"),
    ("/settings/intraday-entries", {"entries": None}, "not_saved")])
def test_every_settings_save_has_a_time_limit_and_is_read_back(monkeypatch, path, form, told):
    """Review, 24 Dec: a save is made under the lock an exit check needs; the Dashboard's category buttons
    and Intraday switch had no limit and never looked whether the database took the change."""
    from pymongo import _csot as csot
    seen, stored = [], {}
    monkeypatch.setattr(db, "mongo_expected", lambda: True)
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "save_settings", lambda o, doc_id="default": seen.append(csot.get_timeout()) or stored.update(o) or True)
    monkeypatch.setattr(db, "load_settings", lambda doc_id="default": seen.append(csot.get_timeout()) or dict(stored))
    cfg = state.cfg()
    was = deepcopy(vars(cfg))
    try:
        form = {k: ("off" if cfg.intraday_entries_enabled else "on") if v is None else v for k, v in form.items()}
        c = _owner()
        seen.clear()
        assert told not in c.post(path, data=form, follow_redirects=False).headers["location"]
        assert len(seen) >= 2 and all(t is not None and 0 < t <= db.LOCKED_PATH_TIMEOUT_S for t in seen)
        monkeypatch.setattr(db, "load_settings", lambda doc_id="default": {})
        cfg.intraday_entries_enabled = not cfg.intraday_entries_enabled
        assert told in c.post(path, data=form, follow_redirects=False).headers["location"]
        assert csot.get_timeout() is None
    finally:
        vars(cfg).update(was)
        state.reload_config()
