"""Row S46 (ROOT-ROUTE-06), owner "OK" + 21 Dec "ship S46 after S39 once all
12 checks pass": a refused Settings save leaves everything as it was (the
scan category included); if the stock-list file cannot be read, typed names
are refused rather than accepted unchecked; a typed 'nan' or 'inf' is refused
by name instead of being stored or crashing the save.

Before: the category was switched first and a later refusal returned without
undoing it; an unreadable list accepted every typed name; float('nan') was
stored, and int(float('inf')) raised OverflowError half-way through, after
some fields were already set."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from web import auth as auth_mod, state
from web.main import app


def _client() -> TestClient:
    c = TestClient(app)
    c.post("/login", data={"email": "owner@sourceborn.in", "password": auth_mod._SEEDED_PWD})
    return c


@pytest.fixture
def snap(monkeypatch):
    """The running config's touched fields, restored after the test."""
    cfg = state.cfg()
    keep = {k: getattr(cfg, k) for k in ("mode", "custom_universe", "kelly_fraction",
                                         "max_sector_positions", "kelly_ic", "preset_overrides")}
    # a save that passes is stored: keep the database out of it
    from web import db
    monkeypatch.setattr(db, "is_connected", lambda: False)
    yield cfg, keep
    for k, v in keep.items():
        setattr(cfg, k, v)
    cfg.apply_mode_preset()


def _other_mode(cfg):
    from web.routes.settings_routes import MODE_CHOICES
    return next(m[0] for m in MODE_CHOICES if m[0] != cfg.mode)


def _post(c, **data):
    return c.post("/settings", data=data, follow_redirects=False)


def _unchanged(cfg, keep):
    for k in ("mode", "custom_universe", "kelly_fraction", "max_sector_positions", "kelly_ic"):
        assert getattr(cfg, k) == keep[k], k


def test_a_refused_universe_leaves_the_category_as_it_was(snap):
    cfg, keep = snap
    r = _post(_client(), mode=_other_mode(cfg), custom_universe="TCS, NOTAREALSTOCK",
              kelly_fraction="0.2")
    assert "saved=universe_unknown" in r.headers["location"]
    _unchanged(cfg, keep)


def test_a_too_long_list_leaves_everything_as_it_was(snap):
    cfg, keep = snap
    from web.routes.settings_routes import _universe_paste_cap
    names = " ".join(f"N{i}" for i in range(_universe_paste_cap(cfg) + 1))
    r = _post(_client(), mode=_other_mode(cfg), custom_universe=names, kelly_fraction="0.2")
    assert "saved=universe_too_big" in r.headers["location"]
    _unchanged(cfg, keep)


@pytest.mark.parametrize("broken", ["raise", "empty"])
def test_an_unreadable_stock_list_refuses_typed_names(snap, monkeypatch, broken):
    cfg, keep = snap

    def load():
        if broken == "raise":
            raise OSError("file gone")
        return []
    monkeypatch.setattr("trading.universes.load_full_universe", load)
    r = _post(_client(), mode=_other_mode(cfg), custom_universe="TCS, MADEUPNAME",
              kelly_fraction="0.2")
    assert "saved=universe_unreadable" in r.headers["location"]
    _unchanged(cfg, keep)


def test_the_unchanged_list_is_not_checked_against_the_file(snap, monkeypatch):
    """The box comes back exactly as shown: no check, so an unreadable file
    cannot block an unrelated change (the ROOT-ROUTE-07 lesson)."""
    cfg, keep = snap
    cfg.custom_universe = ("TCS.NS", "INFY.NS")
    monkeypatch.setattr("trading.universes.load_full_universe",
                        lambda: (_ for _ in ()).throw(OSError("file gone")))
    r = _post(_client(), custom_universe="INFY TCS", kelly_ic="0.04")
    assert "saved=universe_unreadable" not in r.headers["location"]
    assert cfg.kelly_ic == 0.04


@pytest.mark.parametrize("field,value", [
    ("kelly_fraction", "nan"), ("kelly_fraction", "inf"), ("kelly_ic", "-inf"),
    ("max_sector_positions", "inf"), ("max_sector_positions", "nan"),
    ("max_sector_positions", "1e400")])
def test_nan_and_inf_are_refused_by_name_and_nothing_changes(snap, field, value):
    cfg, keep = snap
    data = {"mode": _other_mode(cfg), "kelly_fraction": "0.2", "max_sector_positions": "7",
            "kelly_ic": "0.04", field: value}
    r = _post(_client(), **data)
    assert r.status_code == 303
    loc = r.headers["location"]
    assert "saved=invalid_number" in loc and f"field={field}" in loc
    _unchanged(cfg, keep)


def test_a_clean_save_still_applies_everything(snap):
    cfg, keep = snap
    target = _other_mode(cfg)
    r = _post(_client(), mode=target, kelly_ic="0.04", max_sector_positions="7")
    assert "saved=" in r.headers["location"] and "invalid" not in r.headers["location"]
    assert cfg.mode == target and cfg.kelly_ic == 0.04 and cfg.max_sector_positions == 7


def test_unparseable_text_is_still_skipped_as_before(snap):
    cfg, keep = snap
    r = _post(_client(), kelly_ic="abc", max_sector_positions="7")
    assert "invalid_number" not in r.headers["location"]
    assert cfg.kelly_ic == keep["kelly_ic"] and cfg.max_sector_positions == 7


@pytest.mark.parametrize("saved,marker,text", [
    ("universe_unreadable", "data-settings-universe-unreadable", "could not be read"),
    ("invalid_number&field=kelly_fraction", "data-settings-invalid-number", "kelly_fraction")])
def test_the_page_says_why(saved, marker, text):
    html = _client().get(f"/settings?saved={saved}").text
    assert marker in html and text in html and "Nothing was changed" in html


def test_a_valid_list_edit_with_a_nan_is_not_half_applied(snap):
    cfg, keep = snap
    cfg.custom_universe = ("TCS.NS",)
    keep["custom_universe"] = cfg.custom_universe
    r = _post(_client(), custom_universe="TCS INFY", kelly_fraction="nan")
    assert "saved=invalid_number" in r.headers["location"]
    assert cfg.custom_universe == ("TCS.NS",)             # the list edit was not applied either
