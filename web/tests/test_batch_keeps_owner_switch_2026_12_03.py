"""OWNER ORDER 2026-12-02 (table row S37, Priority Sequence goal R17).

"Your last tap always wins, and a running batch picks up the change at
once." A strategy batch used to put back EVERY setting at its end, so an
Intraday OFF tap made while it ran was undone in memory. It now puts back
only what the batch itself changes (mode, the preset fields, the regime
reserve) and keeps every other setting as it stands when the batch ends.
"""
from types import SimpleNamespace

import pytest

from web import strategy_batch as batch
from web.routes.settings_routes import PRESET_OWNED_FIELDS
# The batch rig (fake engine, fake saves, synchronous worker) of the original
# batch tests; importing the fixture makes it available here.
from web.tests.test_strategy_batch_2026_11_26 import MODES, rig, run, start  # noqa: F401


def _tap_during(rig, at_mode, value):
    """Make the fake scan flip the Intraday switch while `at_mode` runs, the
    way the Dashboard route does it: in place on the live config object."""
    scan = rig.e.scan
    seen = []

    def scan_and_tap():
        if rig.cfg.mode == at_mode:
            rig.cfg.intraday_entries_enabled = value
        seen.append((rig.cfg.mode, rig.cfg.intraday_entries_enabled))
        return scan()
    rig.e.scan = scan_and_tap
    return seen


def test_an_intraday_off_tap_during_a_batch_stays_off_after_it(rig):
    assert rig.cfg.intraday_entries_enabled is True
    before_mode, before_stop = rig.cfg.mode, rig.cfg.stop_loss_pct
    _tap_during(rig, "short", False)
    start(rig)
    report = run(rig)
    assert report["status"] == "complete"
    assert rig.cfg.intraday_entries_enabled is False       # the tap won
    # ...while everything the batch itself changed is back as it was
    assert rig.cfg.mode == before_mode == "intraday"
    assert rig.cfg.stop_loss_pct == before_stop


def test_an_intraday_on_tap_during_a_batch_stays_on_after_it(rig):
    rig.cfg.intraday_entries_enabled = False
    _tap_during(rig, "swing", True)
    start(rig)
    assert run(rig)["status"] == "complete"
    assert rig.cfg.intraday_entries_enabled is True


def test_the_running_batch_sees_the_tap_at_once(rig):
    seen = _tap_during(rig, "short", False)
    start(rig)
    run(rig)
    by_mode = dict(seen)
    assert by_mode["nifty200_momentum"] is True
    assert by_mode["short"] is False
    # the passes after the tap read the new value, not the start-of-batch one
    assert by_mode["swing"] is False and by_mode["positional"] is False


def test_every_batch_owned_field_is_still_put_back(rig):
    from copy import deepcopy
    before = deepcopy(vars(rig.cfg))
    scan = rig.e.scan

    def scan_and_move_reserve():
        rig.cfg.cash_reserve_pct = 0.40          # the engine sets this per scan
        return scan()
    rig.e.scan = scan_and_move_reserve
    start(rig)
    run(rig)
    assert vars(rig.cfg) == before


def test_the_final_journal_line_names_the_setting_that_was_kept(rig):
    _tap_during(rig, "short", False)
    start(rig)
    run(rig)
    lines = [j for j in rig.p.decision_journal if j.get("action") == "OWNER_STRATEGY_BATCH"]
    assert lines and lines[-1]["settings_changed_during_batch_kept"] == ["intraday_entries_enabled"]


def test_a_crashed_batch_also_keeps_the_tap(rig):
    def crash():
        rig.cfg.intraday_entries_enabled = False
        raise RuntimeError("provider down")
    rig.e.scan = crash
    start(rig)
    report = run(rig)
    assert report["status"] == "failed"
    assert rig.cfg.intraday_entries_enabled is False
    assert rig.cfg.mode == "intraday"


def test_the_preset_field_list_matches_the_settings_page_list():
    # settings_routes.PRESET_OWNED_FIELDS is itself pinned against what
    # Config.apply_mode_preset writes (test_audit_fixes_web_2026_07_31).
    assert set(batch.PRESET_FIELDS) == set(PRESET_OWNED_FIELDS)


def test_owner_per_mode_overrides_are_batch_owned():
    snap = {"mode": "intraday", "preset_overrides": {
        "swing": {"max_hold_days": 30}, "intraday": {"take_profit_pct": 0.02}}}
    owned = batch._batch_owned_fields(snap)
    assert {"max_hold_days", "take_profit_pct", "mode", "cash_reserve_pct"} <= owned
    assert "intraday_entries_enabled" not in owned
