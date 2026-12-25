"""Row D11 (23 Dec 2026): size and growth of what is stored, a proposed keep-rule
for each kind, and a restore test that compares bytes and touches nothing of the
app's own. The same test ran on a real MongoDB 8 server (release record)."""
from __future__ import annotations

import ast
import inspect
from datetime import datetime, timedelta
from types import SimpleNamespace

import bson
import pytest
from bson.raw_bson import RawBSONDocument
from fastapi.testclient import TestClient

from web import db, scheduler, state, storage_care as sc


class Rows(list):
    def sort(self, key, direction=1):
        keys = key if isinstance(key, list) else [(key, direction)]
        SORTS.append(keys)
        for k, d in reversed(keys):
            super().sort(key=lambda r: str(r[k]), reverse=d < 0)
        return self

    def limit(self, n): return Rows(self[:n])
    def max_time_ms(self, n): TIMES.append(n); return self


TIMES, SORTS = [], []


class Coll:
    """Documents as bytes, like the server keeps them."""
    def __init__(self, raw=False, data=None): self.data, self.raw = data if data is not None else {}, raw

    def with_options(self, codec_options): return Coll(True, self.data)

    def find(self, q=None, proj=None):
        out = Rows()
        for b in self.data.values():
            d = bson.decode(b)
            rng, ts = (q or {}).get("ts") or {}, d.get("ts")
            own = (q or {}).get("_id")
            if own and not own["$gte"] <= str(d["_id"]) < own["$lt"]:
                continue
            if rng and (not isinstance(ts, str) or ts < rng.get("$gte", "") or ts >= rng.get("$lt", "~")):
                continue
            out.append(RawBSONDocument(b) if self.raw else d)
        return out

    def find_one(self, q): return next((bson.decode(b) for k, b in self.data.items() if k == q["_id"]), None)

    def insert_one(self, d):
        if d["_id"] in self.data:
            from pymongo.errors import DuplicateKeyError
            raise DuplicateKeyError("taken")
        self.data[d["_id"]] = bson.encode(d)

    def insert_many(self, docs, ordered=True):
        for d in docs:
            self.data[d["_id"]] = bytes(d.raw) if isinstance(d, RawBSONDocument) else bson.encode(d)


class DB:
    def __init__(self, name): self.name, self.colls = name, {}
    def __getitem__(self, c): return self.colls.setdefault(c, Coll())
    def list_collection_names(self): return [c for c, v in self.colls.items() if v.data]


class Client:
    def __init__(self): self.dbs, self.dropped = {}, []
    def __getitem__(self, n): return self.dbs.setdefault(n, DB(n))

    def drop_database(self, n):
        self.dropped.append(n)
        for c in self[n].colls.values():               # the same handle stays usable, as on a server
            c.data.clear()


@pytest.fixture
def client():
    c = Client(); s = c["mars"]
    s["portfolio"].insert_many([{"_id": "main", "cash": 1.5, "b": 1, "a": 2}])
    s["trades"].insert_many([{"_id": f"T{i}", "pnl": i / 3} for i in range(450)])
    s["validation_events"].insert_many([{"_id": "E1", "z": b"frames"}])
    s["journal_archive"].insert_many([{"_id": f"{d}-{i}", "ts": f"2026-12-{d}T04:00:0{i}"} for d in (21, 22, 23) for i in range(3)])
    return c


def _live(c): return {n: dict(v.data) for n, v in c["mars"].colls.items()}


# ---- the restore test

def test_every_record_comes_back_the_same_and_nothing_is_left_behind(client, monkeypatch):
    before, copied, marked = _live(client), [], []
    real = Coll.insert_many

    def watch(self, docs, ordered=True):
        docs = list(docs)
        copied.extend(d["_id"] for d in docs)
        marked.append(client["mars_restore_test"][sc.DRILL_MARK].find_one({"_id": "mars"}) is not None)
        real(self, docs, ordered)
    monkeypatch.setattr(Coll, "insert_many", watch)
    rep = sc.restore_test(client, client["mars"])
    assert marked and all(marked)                      # a crash now leaves a database the next run knows as its own
    assert [i for i in copied if i[:3] in ("21-", "22-", "23-")] == ["22-2", "22-1", "22-0"]
    got = {r["name"]: r for r in rep["collections"]}
    assert rep["ok"] is True and got["trades"]["records"] == got["trades"]["restored"] == 450
    assert got["journal_archive"]["records"] == 3 and got["journal_archive"]["part"] == "2026-12-22"             # the 23rd is not over
    assert got["validation_events"]["records"] == 1                                 # each buy's only stored evidence
    # its own index: by _id the server walks the whole archive (the files of row S57 have only _id)
    assert [k for k in SORTS if k != [("_id", -1)]] and all(k in ([("ts", -1), ("_id", -1)], [("_id", -1)]) for k in SORTS)
    assert SORTS.count([("_id", -1)]) == 1
    assert set(TIMES) == {sc.SOURCE_READ_MS} and len(TIMES) >= len(sc.DRILL_SCOPE) - 1      # no file of old refusals yet: nothing to read
    assert _live(client) == {**before, **{n: {} for n in _live(client) if n not in before}}
    assert set(client.dropped) == {"mars_restore_test"} and client["mars_restore_test"].list_collection_names() == []


@pytest.mark.parametrize("fault", ["lost", "changed"])
def test_a_record_that_is_lost_or_changed_fails_it(client, monkeypatch, fault):
    real = Coll.insert_many

    def bad(self, docs, ordered=True):
        docs = list(docs)
        if docs[0]["_id"] == "T0":
            docs = docs[1:] if fault == "lost" else [RawBSONDocument(bson.encode({"_id": "T0", "pnl": 9.0})), *docs[1:]]
        real(self, docs, ordered)
    monkeypatch.setattr(Coll, "insert_many", bad)
    rep = sc.restore_test(client, client["mars"])
    assert rep["ok"] is False and [r["name"] for r in rep["collections"] if not r["same"]] == ["trades"]
    assert client["mars_restore_test"].list_collection_names() == []


def test_the_journal_day_is_the_last_one_with_lines(client):
    """Monday evening after a quiet weekend: Friday is read, not the empty Sunday."""
    col = client["mars"]["journal_archive"]
    col.data.clear(); col.insert_many([{"_id": 1, "ts": "2026-12-25T05:00:00"}, {"_id": 2, "ts": "2026-12-28T05:00:00"}, {"_id": 3, "ts": 7}])
    assert sc._last_full_day(col) == {"ts": {"$gte": "2026-12-25", "$lt": "2026-12-26"}}
    del col.data[1]
    assert sc._last_full_day(col) is None
    rep = sc.restore_test(client, client["mars"])
    got = {r["name"]: r for r in rep["collections"]}
    assert rep["ok"] and got["journal_archive"]["part"] == "no full day yet" and got["journal_archive"]["records"] == 0
    assert got["journal_file_parts"]["part"] == "none yet" and got["journal_file_parts"]["records"] == 0


def test_the_newest_file_of_old_refusals_is_copied_too(client):
    """Row S57: what left the journal is kept only there."""
    parts = client["mars"]["journal_file_parts"]
    parts.insert_many([{"_id": "2026-11-12#00000", "data": b"a"}, {"_id": "2026-11-13#00000", "data": b"b"}, {"_id": "2026-11-13#00001", "data": b"c"}])
    got = {r["name"]: r for r in sc.restore_test(client, client["mars"])["collections"]}["journal_file_parts"]
    assert got["same"] and got["records"] == got["restored"] == 2 and got["part"] == "2026-11-13"


def test_a_second_run_waits_and_a_dead_one_is_cleared(client):
    test = client["mars_restore_test"]
    test[sc.DRILL_MARK].insert_one({"_id": "mars", "run": "other", "at": datetime.utcnow().isoformat()})
    test["trades"].insert_one({"_id": "theirs"})
    with pytest.raises(sc.Busy):
        sc.restore_test(client, client["mars"])
    assert test["trades"].data and client.dropped == []
    test[sc.DRILL_MARK].data.clear()
    test[sc.DRILL_MARK].insert_one({"_id": "mars", "run": "dead", "at": (datetime.utcnow() - timedelta(minutes=31)).isoformat()})
    assert sc.restore_test(client, client["mars"])["ok"] is True


def test_a_run_that_lost_its_lease_does_not_remove_the_next_ones_database(client, monkeypatch):
    real = sc._last_full_day

    def taken_over(col):
        mark = client["mars_restore_test"][sc.DRILL_MARK]
        mark.data.clear(); mark.insert_one({"_id": "mars", "run": "next", "at": "9999"})
        return real(col)
    monkeypatch.setattr(sc, "_last_full_day", taken_over)
    sc.restore_test(client, client["mars"])
    assert client.dropped == []


def test_both_starting_at_once_only_one_gets_it(client, monkeypatch):
    monkeypatch.setattr(DB, "list_collection_names", lambda self: [])               # neither saw the other yet
    client["mars_restore_test"][sc.DRILL_MARK].insert_one({"_id": "mars", "run": "first", "at": "2026"})
    with pytest.raises(sc.Busy):
        sc.restore_test(client, client["mars"])


def test_a_database_it_did_not_make_is_left_alone(client):
    client["mars_restore_test"]["mine"].insert_one({"_id": 1})
    with pytest.raises(RuntimeError, match="left alone"):
        sc.restore_test(client, client["mars"])
    assert client.dropped == [] and client["mars_restore_test"]["mine"].data
    client["mars_restore_test"][sc.DRILL_MARK].insert_one({"_id": "mars", "at": "2026-01-01"})      # its own leftover after a crash
    assert sc.restore_test(client, client["mars"])["ok"] is True


def test_it_reads_the_file_back_not_the_copy_in_memory(client, monkeypatch, tmp_path):
    real = bson.decode_file_iter
    seen = []
    monkeypatch.setattr(bson, "decode_file_iter", lambda fh, codec_options=None: seen.append(fh.name) or real(fh, codec_options=codec_options))
    sc.restore_test(client, client["mars"], workdir=str(tmp_path))
    assert len(seen) == len(sc.DRILL_SCOPE) and all(n.startswith(str(tmp_path)) for n in seen) and not list(tmp_path.iterdir())


def test_an_interrupted_test_still_removes_its_database(client, monkeypatch):
    monkeypatch.setattr(sc, "_last_full_day", lambda c: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        sc.restore_test(client, client["mars"])
    assert client["mars_restore_test"].list_collection_names() == []


def test_the_login_token_is_never_copied():
    assert "upstox_token" not in {n for n, _ in sc.DRILL_SCOPE} and "settings" not in {n for n, _ in sc.DRILL_SCOPE}


def test_the_only_thing_this_module_can_remove_is_its_own_test_database():
    calls = [n for n in ast.walk(ast.parse(inspect.getsource(sc))) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
    drops = [c for c in calls if c.func.attr.startswith(("drop", "delete"))]
    assert len(drops) == 2 and all(c.func.attr == "drop_database" and c.args[0].id in ("name", "test_name") for c in drops)
    assert "test_name, run = source.name + DRILL_SUFFIX" in inspect.getsource(sc.restore_test) and inspect.getsource(sc).count("_claim(client, test_name, run)") == 1


# ---- the job and its report

@pytest.fixture
def live(client, monkeypatch):
    box = SimpleNamespace(docs={}, c=client, p=state.portfolio())
    monkeypatch.setattr(db, "_CLIENT", client); monkeypatch.setattr(db, "_DB", client["mars"])
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "load_settings", lambda doc_id="default": dict(box.docs.get(doc_id) or {}))
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": dict(box.docs.get(doc_id) or {}))
    monkeypatch.setattr(db, "save_settings", lambda d, doc_id="default": box.docs.setdefault(doc_id, {}).update(d) or True)
    monkeypatch.setattr(db, "storage_stats", lambda top=12: {"collections": [{"name": "trades", "data_mb": 2.0, "index_mb": 0.5, "count": 450}]})
    monkeypatch.setattr(box.p, "decision_journal", []); monkeypatch.setattr(box.p, "save", lambda *a, **k: True)
    return box


def test_the_result_is_stored_and_journaled_whichever_way_it_goes(live, monkeypatch):
    rep = sc.run_drill("monthly")
    assert rep["ok"] and live.docs[sc.DRILL_DOC]["last_ok"] == rep["at"]
    assert live.p.decision_journal[-1]["action"] == "RESTORE_TEST_PASSED" and "455 records" in live.p.decision_journal[-1]["why"]
    assert "run settings, and the journal of 2026-12-22" in live.p.decision_journal[-1]["why"]        # no file of old refusals yet
    monkeypatch.setattr(sc, "restore_test", lambda *a, real=sc.restore_test: (lambda r: {**r, "collections": [
        {**c, "records": 1} if c["name"] == "journal_file_parts" else c for c in r["collections"]]})(real(*a)))
    sc.run_drill("monthly")
    assert "run settings, the newest file of old scan refusals and the journal of" in live.p.decision_journal[-1]["why"]
    rep = {**rep, "at": live.docs[sc.DRILL_DOC]["last_ok"]}
    monkeypatch.setattr(sc, "restore_test", lambda *a: 1 / 0)
    bad = sc.run_drill("monthly")
    assert bad["ok"] is False and live.docs[sc.DRILL_DOC]["last_ok"] == rep["at"] and live.docs[sc.DRILL_DOC]["last"]["error"].startswith("ZeroDivisionError")
    assert live.p.decision_journal[-1]["action"] == "RESTORE_TEST_FAILED" and "not touched" in live.p.decision_journal[-1]["why"]
    n = len(live.p.decision_journal)
    with sc._DRILL_LOCK:
        assert "already running" in sc.run_drill("your tap")["error"]
    monkeypatch.setattr(sc, "restore_test", lambda *a: (_ for _ in ()).throw(sc.Busy("already running")))
    assert "already running" in sc.run_drill("your tap")["error"]
    assert len(live.p.decision_journal) == n and live.docs[sc.DRILL_DOC]["last"]["error"].startswith("Zero")      # busy is not a failure


def test_every_evening_a_reading_and_once_a_month_the_test(live, monkeypatch):
    ran = []
    monkeypatch.setattr(sc, "run_drill", ran.append)
    sc.evening_job()
    assert ran == ["monthly"] and list(live.docs[sc.LOG_DOC]["days"].values()) == [{"trades": [2.5, 450]}]
    live.docs[sc.DRILL_DOC] = {"last_ok": (datetime.utcnow() - timedelta(days=29)).isoformat()}
    sc.evening_job()
    assert ran == ["monthly"]
    live.docs[sc.DRILL_DOC] = {"last_ok": (datetime.utcnow() - timedelta(days=30, minutes=1)).isoformat()}
    sc.evening_job()
    assert ran == ["monthly", "monthly"]
    monkeypatch.setattr(db, "is_connected", lambda: False)
    sc.evening_job()
    monkeypatch.setattr(db, "is_connected", lambda: 1 / 0)
    sc.evening_job()
    assert len(ran) == 2
    assert "_storage_evening, \"cron\", hour=21, minute=40" in inspect.getsource(scheduler)


def test_a_missing_reading_stores_nothing_and_old_ones_roll_off(live, monkeypatch):
    monkeypatch.setattr(db, "storage_stats", lambda top=12: None)
    assert sc.record_sizes("2026-12-23") is False and sc.LOG_DOC not in live.docs
    stats = {"collections": [{"name": "a", "data_mb": 1, "index_mb": 0, "count": 1}]}
    for i in range(sc.KEEP_DAYS + 3):
        assert sc.record_sizes((datetime(2027, 1, 1) + timedelta(days=i)).date().isoformat(), stats)
    days = live.docs[sc.LOG_DOC]["days"]
    assert len(days) == sc.KEEP_DAYS and min(days) == "2027-01-04"
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="default": 1 / 0)
    with pytest.raises(ZeroDivisionError):                                          # the job logs it; nothing is saved over the readings
        sc.record_sizes("2027-06-01", stats)
    assert live.docs[sc.LOG_DOC]["days"] == days


def test_sizes_are_read_in_bytes(monkeypatch):
    """With a scale the server cuts every figure to whole MB."""
    asked = []

    def command(*a, **k):
        asked.append((a, k))
        return {"dataSize": 1_550_000, "indexSize": 0, "objects": 3} if a[0] == "dbStats" else {"size": 1_550_000, "totalIndexSize": 40_000, "count": 3}
    monkeypatch.setattr(db, "_CONNECTED", True); monkeypatch.setattr(db, "_CLIENT", None)
    monkeypatch.setattr(db, "_DB", SimpleNamespace(command=command, list_collection_names=lambda: ["delivery_daily"]))
    got = db.storage_stats()
    assert got["data_mb"] == 1.5 and got["collections"] == [{"name": "delivery_daily", "data_mb": 1.478, "index_mb": 0.038, "count": 3}]
    assert all(k == {} for _, k in asked)


# ---- growth

def test_growth_is_measured_between_readings_and_never_guessed():
    assert sc.growth({}) == []
    one = {r["name"]: r for r in sc.growth({"2026-12-23": {"journal_archive": [1316.0, 619450], "trades": [2.0, 900]}})}
    assert one["trades"]["mb_day"] is None and one["trades"]["year_mb"] is None
    j = one["journal_archive"]                                      # against the reading of 27 Nov, 26 days before
    assert j["since"] == "2026-11-27" and j["mb_day"] == 41.538 and j["records_day"] == 19183
    assert j["year_mb"] is None and j["levels"]                     # row S57: it stops growing at 90 days of scan refusals
    v = {r["name"]: r for r in sc.growth({"2026-12-13": {"trades": [2.0, 9]}, "2026-12-23": {"trades": [3.0, 9]}})}["trades"]
    assert v["year_mb"] == round(3 + 0.1 * 365) and not v["levels"]
    two = {r["name"]: r for r in sc.growth({"2026-12-23": {"trades": [2.0, 900]}, "2027-01-30": {"trades": [5.0, 1000]}, "2027-01-20": {"trades": [4.0, 950]}})}
    assert two["trades"]["since"] == "2027-01-20" and two["trades"]["mb_day"] == 0.1      # only the last 30 days count
    down = {r["name"]: r for r in sc.growth({"2026-12-23": {"trades": [2.0, 9], "portfolio": [12.0, 1]}, "2026-12-24": {"trades": [1.0, 9], "portfolio": [13.0, 1]}})}
    assert down["trades"]["mb_day"] == -1.0 and down["trades"]["year_mb"] is None          # a clean-up is not projected below nothing
    assert down["portfolio"]["mb_day"] == 1.0 and down["portfolio"]["year_mb"] is None     # one document, 16 MB at most


def test_every_collection_the_app_writes_has_a_rule():
    import re
    src = inspect.getsource(db)
    used = set(re.findall(r"_DB\.([a-z_]+)\.", src)) - {"command"}
    assert used and used <= set(sc.RULES), used - set(sc.RULES)
    assert sc.growth({"2026-12-23": {"brand_new": [1.0, 1]}})[0]["rule"] == "no rule yet"


# ---- the page

@pytest.fixture
def page(live, monkeypatch):
    from web import auth
    from web.main import app
    who = {"email": "o", "role": "owner", "name": "o"}
    monkeypatch.setattr(auth, "current_user", lambda r: dict(who))
    monkeypatch.setattr("web.routes.reports_routes._generate_all", dict)
    return SimpleNamespace(get=lambda: " ".join(TestClient(app).get("/reports").text.split()), who=who, live=live,
                           post=lambda: TestClient(app).post("/reports/restore-test", follow_redirects=False).headers["location"])


def test_the_page_shows_size_growth_rule_and_the_last_test(page):
    body = page.get()
    assert "The first size reading is taken at 21:40 tonight" in body and "No restore test has run yet" in body
    page.live.docs[sc.LOG_DOC] = {"days": {"2026-12-23": {"journal_archive": [1316.0, 619450], "trades": [2.0, 900]}}}
    sc.run_drill("monthly")
    body = page.get()
    assert 'data-restore-test="ok"' in body and "all the same" in body and "scan refusals 90 days" in body
    assert "41.5 MB" in body and "not known yet" in body and "Nothing is removed until you approve a rule" in body
    page.live.docs[sc.DRILL_DOC]["last"].update(ok=False, error="boom")
    assert "Restore test failed" in page.get() and "Your data was not touched" in page.get()


def test_the_button_is_the_owners_and_waits_for_the_close(page, monkeypatch):
    ran = []
    monkeypatch.setattr(sc, "run_drill", ran.append)
    from web import clock
    at = lambda h, m, day=23: monkeypatch.setattr(clock, "ist_now", lambda: datetime(2026, 12, day, h, m))      # noqa: E731
    for h, m in ((8, 30), (9, 14), (12, 0), (15, 44)):
        at(h, m)
        assert "restore_wait" in page.post() and ran == []
    at(12, 0, day=26)                                                              # a Saturday
    assert "restore_started" in page.post()
    for _ in range(50):
        if ran: break
        __import__("time").sleep(0.02)
    assert ran == ["your tap"]
    for h, m in ((8, 29), (15, 45)):
        at(h, m)
        assert "restore_started" in page.post()
    ran[:] = ["your tap"]
    page.who["role"] = "viewer"
    assert page.post() == "/reports" and len(ran) == 1


def test_a_page_without_a_database_says_so(page, monkeypatch):
    monkeypatch.setattr(db, "is_connected", lambda: False)
    assert "The database is not connected." in page.get()
