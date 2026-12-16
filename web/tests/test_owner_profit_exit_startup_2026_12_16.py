"""OWN-EXIT5-01 (owner, 16 Dec 2026, "one time ... from back end"): the order
is armed by the real start-up, and its record rides the start-up's one
checkpoint save - arming adds no save of its own (the start-up order of
XR-071: one checkpoint, then broker work)."""
from copy import deepcopy
from datetime import datetime

import pytest

from trading.engine import OWNER_PROFIT_EXIT
from web import db, state
from web.tests.test_portfolio_save_guard_2026_11_20 import (  # noqa: F401
    NOW, engine, pick, storage)
from web.tests.test_save_startup_recovery_2026_11_25 import (
    financial, isolate_bootstrap, unconfirmed)

ID = OWNER_PROFIT_EXIT["id"]


@pytest.mark.parametrize("day, armed", [(datetime(2026, 12, 16, 3, 0), True),
                                         (datetime(2026, 12, 18, 3, 0), False)])
def test_the_real_start_up_arms_the_order_in_its_one_checkpoint(engine, storage, monkeypatch, day, armed):
    import web.state as st
    p = engine.portfolio
    engine._open(pick("HELD.NS"), 10, 100., NOW)
    assert p.save() is True
    expected = financial(storage.doc)
    persisted = deepcopy(storage.doc)
    assert ID not in (persisted.get("owner_orders") or {})
    unconfirmed(monkeypatch, p)
    isolate_bootstrap(monkeypatch, p)
    monkeypatch.setattr(db, "load_portfolio", lambda *, strict=False: deepcopy(persisted))
    events = []
    original_replace = storage.replace_one

    def replace(*args, **kwargs):
        events.append("checkpoint")
        return original_replace(*args, **kwargs)
    monkeypatch.setattr(storage, "replace_one", replace)
    monkeypatch.setattr(state, "_attach_broker_if_persisted", lambda: events.append("broker"))
    storage.ack = True

    class Clock(datetime):
        @classmethod
        def utcnow(cls):
            return day
    monkeypatch.setattr(st, "datetime", Clock)

    state._bootstrap()

    assert events == ["checkpoint", "broker"]
    assert financial(storage.doc) == expected
    saved = (storage.doc.get("owner_orders") or {}).get(ID)
    if armed:
        assert saved and saved["state"] == "armed"
        assert any(e.get("action") == "OWNER_ORDER_ARMED" for e in state._PORTFOLIO.decision_journal)
    else:
        assert saved is None
