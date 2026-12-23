"""Rows D1, D31, D32, D45: NSE's evening files. The samples below are cut from the
real files of 22 Dec 2026."""
import io
import re
import zipfile
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from trading import external_panels as XP, nse_daily as ND, register_v4 as RV, triggers as TR
from web import db, nse_files, resource_feed, state

DAY, TODAY = date(2026, 12, 22), date(2026, 12, 23)
HEAD = ("ScripCode,Symbol,Nse Exclusive,Status,Series,GSM,Long_Term_Additional_Surveillance_Measure (Long Term ASM),Unsolicited_SMS,"
        "Insolvency_Resolution_Process(IRP),Short_Term_Additional_Surveillance_Measure (Short Term ASM),Default,ICA,Pledge,ESM,"
        "Under BZ/SZ Series,Derivative contracts in the scrip to be moved out of F and O")


def _reg(sym, gsm="100", lt="100", irp="100", st="100", pledge="100", esm="100", bz="100", fo="100"):
    return f"NA,{sym},N,A,EQ,{gsm},{lt},100,{irp},{st},100,100,{pledge},{esm},{bz},{fo}"


def _zip(text):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("combineoi_22122026.xml", "<x/>")
        z.writestr("combineoi_22122026.csv", text)
    return b.getvalue()


@pytest.fixture
def nse():
    fill = [f"FILL{i}" for i in range(1000)]
    files = {
        "REG1_IND221226.csv": "\n".join([HEAD, _reg("KAYNES"), _reg("AGSTRA", gsm="0", irp="0", bz="0"), _reg("AAATECH", lt="1"), _reg("GLFL", lt="4", st="2"),
                                         _reg("21STCENMGM", esm="1"), _reg("PLDG", pledge="1", fo="0"), *map(_reg, fill)]),
        "sec_list.csv": "\n".join(["Symbol,Series,Security Name,Band,Remarks", 'KAYNES,EQ,"KAYNES LTD",No Band,-', "AGSTRA,BZ,AGS,5,GSM STAGE - 0", "LGHL,EQ,LG,10,-", "ZTWO,EQ,Z,20,-",
                                   *(f"{f},EQ,F,20,-" for f in fill)]),
        "fo_secban.csv": "Securities in Ban For Trade Date 23-DEC-2026:\n1,AMBUJACEM\n2,KAYNES\n",
        "combineoi_22122026.zip": _zip("Date, ISIN, Scrip Name, NSE Symbol, MWPL, Open Interest, Future Equivalent Open Interest, Limit for Next Day\r\n"
                                       "22-DEC-2026,INE079A01024,AMBUJA CEMENTS LTD,AMBUJACEM,1000,1100,902.44,No Fresh Positions\r\n22-DEC-2026,X,TCS,TCS,1000,100,95,900\r\n"),
        "bulk.csv": "Date,Symbol,Security Name,Client Name,Buy/Sell,Quantity Traded,Trade Price / Wght. Avg. Price,Remarks\n"
                    "22-DEC-2026,AARNAV,Aarnav Fashions Limited,AGARWAL SUMIT,BUY,313000,37.49,-\n22-DEC-2026,TCS,Tata,\"FUND, ONE\",SELL,\"1,000\",3000.5,-\n",
        "block.csv": "Date,Symbol,Security Name,Client Name,Buy/Sell,Quantity Traded,Trade Price / Wght. Avg. Price\n22-DEC-2026,SYRMA,Syrma,A FUND,BUY,5,10\n21-DEC-2026,OLD,Old,B,SELL,5,10\n",
        "shortselling_22122026.csv": '"Security Name","Symbol Name","Trade Date","Quantity"\n"CHAMBAL","CHAMBLFERT","21-Dec-2026","25"\n"TATA ELXSI       ","TATAELXSI","21-Dec-2026","400"\n',
        "fao_participant_vol_22122026.csv": '""Participant wise Trading Volume (no. of contracts) in Equity Derivatives as on Dec 22, 2026"",,,\nClient Type,Future Index Long,Future Index Short,Future Stock Long,Future Stock Short       ,'
                                            "Option Index Call Long,Option Index Put Long,Option Index Call Short,Option Index Put Short,Option Stock Call Long,Option Stock Put Long,Option Stock Call Short,Option Stock Put Short\n"
                                            "Client,1,2,3,4,5,6,7,8,9,10,11,12\nFII,13283,17864,500200,478245,1,2,3,4,5,6,7,8\n"}
    get = lambda url: (lambda x: x.encode() if isinstance(x, str) else x)(files.get(url.rsplit("/", 1)[-1]))      # noqa: E731
    return SimpleNamespace(files=files, get=get)


# ---------------------------------------------------------------- the files
def test_the_watch_lists_read_as_nse_prints_them(nse):
    got = ND.surveillance(DAY, nse.get)
    t = {}
    for part in got["tags"].values():
        for sym, tags in part.items():
            t.setdefault(sym, []).extend(tags)
    assert t["AGSTRA"] == ["GSM 0", "insolvency", "BZ series", "band 5%"] and t["AAATECH"] == ["ASM I"]
    assert t["GLFL"] == ["ASM IV", "ASM short-term II"] and t["21STCENMGM"] == ["ESM I"] and t["PLDG"] == ["pledge watch", "leaves F&O"]
    assert t["KAYNES"] == ["F&O ban"] and t["AMBUJACEM"] == ["F&O ban"] and t["LGHL"] == ["band 10%"] and "ZTWO" not in t and "FILL1" not in t
    assert got["limits"] == {"AMBUJACEM": 90.2, "TCS": 9.5} and (got["day"], got["ban_day"], len(got["parts"])) == ("2026-12-22", "2026-12-23", 4)


@pytest.mark.parametrize("name,bad,parts", [
    ("sec_list.csv", None, 3), ("sec_list.csv", "Symbol,Series,Security Name,Band,Remarks\nA,EQ,A,5,-\n", 3),
    ("fo_secban.csv", None, 3), ("fo_secban.csv", "Securities in Ban For Trade Date 22-DEC-2026:\n1,OLDBAN\n", 3),
    ("combineoi_22122026.zip", b"not a zip", 3), ("combineoi_22122026.zip", None, 3), ("sec_list.csv", "renamed", 3), ("combineoi_22122026.zip", "renamed", 3)])
def test_a_missing_part_is_missing_not_empty(nse, name, bad, parts):
    if bad == "renamed":                                                     # a changed column costs its own part only
        bad = nse.files[name].replace(",Band,", ",Price Band,") if name == "sec_list.csv" else _zip("Date, NSE Symbol, MWPL, Future Equivalent\r\n22-DEC-2026,TCS,1000,95\r\n")
    nse.files[name] = bad
    got = ND.surveillance(DAY, nse.get)
    assert len(got["parts"]) == parts and "OLDBAN" not in str(got["tags"]) and (got["ban_day"] == "") == (name == "fo_secban.csv")


@pytest.mark.parametrize("bad", [None, "<html>no</html>", "\n".join([HEAD, _reg("ONE")]), "keep", "renamed"])
def test_a_wrong_watch_file_gives_nothing(nse, bad):
    text = nse.files["REG1_IND221226.csv"]
    nse.files["REG1_IND221226.csv"] = (text.replace(",ESM,", ",NEW,").replace("Status", "ESM status") if bad == "keep"
                                       else text.replace("Symbol", "SYMBOL", 1) if bad == "renamed" else bad)
    assert ND.surveillance(DAY, nse.get) is None
    assert ND.surveillance(DAY, nse.get, have=("watch lists", "price bands"))["parts"] == ["F&O ban", "position limits"]           # a held part is not asked for


def test_the_deals_of_the_day_row_for_row(nse):
    got = ND.deals(nse.get)
    assert got == {"day": "2026-12-22", "rows": [["bulk", "2026-12-22", "AARNAV", "BUY", 313000.0, 37.49, "AGARWAL SUMIT"],
                                                 ["bulk", "2026-12-22", "TCS", "SELL", 1000.0, 3000.5, "FUND, ONE"], ["block", "2026-12-22", "SYRMA", "BUY", 5.0, 10.0, "A FUND"]]}
    nse.files["bulk.csv"] = nse.files["bulk.csv"].split("\n")[0] + "\nNO RECORDS\n"
    assert ND.deals(nse.get) is None
    nse.files["bulk.csv"] = None
    assert ND.deals(nse.get) is None


def test_deals_need_both_files(nse):
    nse.files["block.csv"] = None
    assert ND.deals(nse.get) is None


def test_short_selling_carries_its_own_day(nse):
    assert ND.short_selling(DAY, nse.get) == {"day": "2026-12-21", "qty": {"CHAMBLFERT": 25.0, "TATAELXSI": 400.0}}
    nse.files["shortselling_22122026.csv"] += '"X","X","18-Dec-2026","1"\n'
    assert ND.short_selling(DAY, nse.get) is None and ND.short_selling(TODAY, nse.get) is None


def test_what_foreign_investors_bought_and_sold(nse):
    got = ND.participant_trades(DAY, nse.get)
    assert got["day"] == "2026-12-22" and got["groups"]["FII"] == {
        "index futures": [13283, 17864], "stock futures": [500200, 478245], "index calls": [1, 3], "index puts": [2, 4], "stock calls": [5, 7], "stock puts": [6, 8]}
    nse.files["fao_participant_vol_22122026.csv"] = nse.files["fao_participant_vol_22122026.csv"].replace("Dec 22", "Dec 21")
    assert ND.participant_trades(DAY, nse.get) is None                      # yesterday's file under today's name


# ---------------------------------------------------------------- the job
@pytest.fixture
def world(monkeypatch, nse):
    w = SimpleNamespace(store={}, settings={}, p=SimpleNamespace(decision_journal=[], save=lambda: True, positions={}), refuse=False, nse=nse, asked=[])

    def save(feed, doc):
        if w.refuse:
            return False
        w.store[(feed, doc["day"])] = {**doc, "feed": feed}
        return True
    monkeypatch.setattr(db, "is_connected", lambda: True)
    monkeypatch.setattr(db, "save_nse_day", save)
    monkeypatch.setattr(db, "load_nse_days", lambda feed, limit, strict=False: [v for k, v in sorted(w.store.items(), key=lambda x: x[0][1], reverse=True) if k[0] == feed][:limit])
    monkeypatch.setattr(db, "save_settings", lambda d, doc_id="settings": w.settings.update(d))
    monkeypatch.setattr(db, "load_settings", lambda doc_id="settings": dict(w.settings))
    monkeypatch.setattr(db, "load_settings_strict", lambda doc_id="settings": dict(w.settings))
    monkeypatch.setattr(state, "portfolio", lambda: w.p)
    monkeypatch.setattr(nse_files, "_CACHE", {})
    monkeypatch.setattr(nse_files, "_today", lambda: TODAY)
    get = lambda url: (w.asked.append(url.rsplit("/", 1)[-1]), nse.get(url))[1]                                    # noqa: E731
    w.src = SimpleNamespace(surveillance=lambda d, have=(): ND.surveillance(d, get, have), deals=lambda: ND.deals(get),
                            short_selling=lambda d: ND.short_selling(d, get), participant_trades=lambda d: ND.participant_trades(d, get),
                            cash_flows=lambda: None, open_interest=lambda d: None)            # rows D2 and D45 part 1: test_open_interest_2026_12_23.py
    w.run = lambda where="21:20", today=DAY: nse_files.run(where, today, w.src)
    XP.set_deals_reader(None)
    yield w
    XP.set_deals_reader(None)
    XP.forget_deals()


def test_one_evening_is_stored_once(world):
    rep = world.run()
    assert sorted(world.store) == [("deals", "2026-12-22"), ("shorts", "2026-12-21"), ("tags", "2026-12-22"), ("trades", "2026-12-22")]
    assert rep["days"] == {"tags": "2026-12-22", "deals": "2026-12-22", "shorts": "2026-12-21", "trades": "2026-12-22", "cash": "", "oi": ""} == world.settings[nse_files.REPORT_KEY]["days"]
    world.asked.clear()
    assert world.run()["saved"] == [] and not any("REG1" in x or "_22122026" in x or x in ("sec_list.csv", "fo_secban.csv") for x in world.asked)
    assert world.run("08:40", TODAY)["saved"] == world.run("12:40", TODAY)["saved"] == [] and world.p.decision_journal == []


def test_a_file_that_was_still_growing_is_read_again(world, nse):
    ban, bulk = nse.files["fo_secban.csv"], nse.files["bulk.csv"]
    nse.files["fo_secban.csv"], nse.files["bulk.csv"] = None, "\n".join(bulk.split("\n")[:2]) + "\n"
    world.run("19:50")
    assert len(world.store[("deals", "2026-12-22")]["rows"]) == 2 and len(world.store[("tags", "2026-12-22")]["parts"]) == 3
    nse.files["fo_secban.csv"], nse.files["bulk.csv"] = ban, bulk
    assert sorted(world.run()["saved"]) == ["deals 2026-12-22", "tags 2026-12-22"]
    nse.files["fo_secban.csv"], nse.files["bulk.csv"] = None, "\n".join(bulk.split("\n")[:2]) + "\n"              # a poorer copy replaces nothing
    assert world.run()["saved"] == [] and len(world.store[("deals", "2026-12-22")]["rows"]) == 3


def test_a_late_part_joins_the_ones_held(world, nse):
    """19:50: three parts, today's ban list still there. 21:20: tomorrow's ban list, but the band file does not answer."""
    ban, bands = nse.files["fo_secban.csv"], nse.files["sec_list.csv"]
    nse.files["fo_secban.csv"] = "Securities in Ban For Trade Date 22-DEC-2026:\n1,OLDBAN\n"
    rep = world.run("19:50")
    assert rep["tags_missing"] == ["F&O ban"]
    nse.files["fo_secban.csv"], nse.files["sec_list.csv"] = ban, None
    assert "tags 2026-12-22" in world.run()["saved"]
    doc = world.store[("tags", "2026-12-22")]
    assert doc["parts"] == list(ND.PARTS) and doc["ban_day"] == "2026-12-23" and doc["tags"]["price bands"]["LGHL"] == ["band 10%"] and doc["limits"]["TCS"] == 9.5
    assert [x["text"] for x in nse_files.tags_for(["KAYNES.NS"])["KAYNES.NS"]] == ["F&O ban"] and bands
    old = nse.files.pop("REG1_IND221226.csv")
    nse.files["REG1_IND211226.csv"] = old                                          # tonight's list no longer answers: yesterday's is not taken
    assert not any(x.startswith("tags") for x in world.run()["saved"]) and ("tags", "2026-12-21") not in world.store


def test_one_changed_file_costs_only_itself(world, nse, monkeypatch):
    nse.files["fao_participant_vol_22122026.csv"] = nse.files["fao_participant_vol_22122026.csv"].replace("Option Stock Put Short", "Option Stock Put Shorts")
    cleared = []
    monkeypatch.setattr(XP, "forget_deals", lambda: cleared.append(1))
    rep = world.run()
    assert rep["failed"] == ["trades"] and {k[0] for k in world.store} == {"deals", "tags", "shorts"} and cleared == [1]
    row = {r["key"]: r for r in nse_files.source_rows(world.settings, datetime(2026, 12, 22, 22))}
    assert "could not be read at the last look" in row["nse_trades"]["error"] and row["nse_deals"]["status"] == "STORED" and row["nse_deals"]["error"] == ""
    monkeypatch.setattr(world.src, "surveillance", lambda d, have=(): 1 / 0)
    world.store.clear()
    assert world.run()["failed"] == ["tags", "trades"] and ("deals", "2026-12-22") in world.store


def test_the_morning_run_takes_last_evenings_files(world):
    assert "tags 2026-12-22" in world.run("08:40", TODAY)["saved"] and world.p.decision_journal == []


def test_a_lost_day_of_deals_is_said_once_and_why(world, nse, monkeypatch):
    bulk = nse.files.pop("bulk.csv")
    world.run()
    world.run("08:40", TODAY)
    assert world.p.decision_journal == []                                          # the midday run may still get it
    world.run("12:40", TODAY)
    line = world.p.decision_journal[-1]
    assert line["action"] == "DATA_REFRESH_NSE_FILES" and "deals of 2026-12-22 were not received, and NSE" in line["why"]
    nse.files["bulk.csv"] = bulk
    save = db.save_nse_day
    monkeypatch.setattr(db, "save_nse_day", lambda feed, doc: False if feed == "deals" else save(feed, doc))
    world.run("12:40", TODAY)
    assert "were received but the database did not store them" in world.p.decision_journal[-1]["why"]
    monkeypatch.setattr(db, "save_nse_day", save)
    monkeypatch.setattr(world.src, "deals", lambda: 1 / 0)
    world.run("12:40", TODAY)
    assert "could not be read (the file may have changed)" in world.p.decision_journal[-1]["why"] and len(world.p.decision_journal) == 3


def test_a_holiday_the_list_lacks_is_no_lost_day(world, nse):
    """Friday 18 Dec has no file of any kind, Thursday and Monday have theirs."""
    from trading.corporate_actions import recent_sessions
    name = "fao_participant_vol_%s.csv"
    text = nse.files[name % "22122026"]
    for d, t in (("21122026", "Dec 21"), ("17122026", "Dec 17"), ("16122026", "Dec 16")):
        nse.files[name % d] = text.replace("Dec 22", t)
    assert recent_sessions(DAY, 4)[2] == "2026-12-18"
    assert world.run("19:50")["no_session"] == [] and world.run("21:20")["no_session"] == ["2026-12-18"]           # twice, not once
    world.store[("deals", "2026-12-17")] = {"day": "2026-12-17", "rows": [], "feed": "deals"}
    nse_files._CACHE.clear()
    world.settings[nse_files.REPORT_KEY]["no_session"].insert(0, "2026-12-01")        # before the first stored day nothing is claimed
    assert [d["day"] for d in nse_files.stored_deals()] == ["2026-12-17", "2026-12-18", "2026-12-22"]
    world.settings[nse_files.REPORT_KEY]["no_session"].remove("2026-12-01")
    nse.files[name % "18122026"] = text.replace("Dec 22", "Dec 18")                 # it was a session after all
    assert world.run()["no_session"] == []
    world.store.clear(); world.settings.clear()
    nse.files.clear()
    nse_files.run("12:40", date(2026, 12, 21), world.src)                                                       # Monday: Friday had no file at all
    assert world.p.decision_journal == []


def test_it_never_raises_and_claims_nothing(world, monkeypatch):
    world.refuse = True
    rep = world.run()
    assert rep["saved"] == [] and rep["days"]["deals"] == "" and len(rep["refused"]) == 4
    monkeypatch.setattr(db, "load_nse_days", lambda feed, limit, strict=False: 1 / 0 if strict else [])
    assert world.run() == {}                                                        # a failed read is not an empty store
    nse_files._CACHE.clear()
    assert nse_files.stock_facts("KAYNES.NS") is None
    with pytest.raises(ZeroDivisionError):
        nse_files.stored_deals()
    monkeypatch.setattr(db, "load_nse_days", lambda *a, **k: 1 / 0)
    nse_files._CACHE.clear()
    assert nse_files.tags_for(["KAYNES.NS"]) == {} and nse_files.stock_facts("KAYNES.NS") is None and nse_files.group_trades() is None
    monkeypatch.setattr(db, "is_connected", lambda: False)
    assert world.run() == {}


# ---------------------------------------------------------------- what the screens show
def test_the_tags_of_a_stock_with_their_day(world, monkeypatch):
    world.run()
    got = nse_files.tags_for(["KAYNES.NS", "AGSTRA.NS", "TCS.NS"])
    assert [x["text"] for x in got["AGSTRA.NS"]] == ["GSM 0", "insolvency", "BZ series", "band 5%"] and "TCS.NS" not in got
    assert got["KAYNES.NS"][0]["why"].endswith("NSE, 2026-12-22, for 2026-12-23") and "no new futures" in got["KAYNES.NS"][0]["why"]
    assert all(x["why"][0] != "." for v in got.values() for x in v)
    assert [x["why"][:24] for x in nse_files.tags_for(["GLFL.NS"])["GLFL.NS"]] == ["NSE's extra watch on unu", "the same watch, for a mo"]
    monkeypatch.setattr(nse_files, "_today", lambda: date(2026, 12, 24))                    # the ban was for the 23rd only
    assert "KAYNES.NS" not in nse_files.tags_for(["KAYNES.NS", "AGSTRA.NS"])
    monkeypatch.setattr(nse_files, "_today", lambda: date(2026, 12, 28))                    # six days old: not shown beside a stock
    assert nse_files.tags_for(["AGSTRA.NS"]) == {} and nse_files.stock_facts("AGSTRA.NS")["day"] == ""


def test_the_stock_card_and_the_pages_render_it(world, monkeypatch):
    world.run()
    f = nse_files.stock_facts("TCS.NS")
    assert f["limit_used"] == 9.5 and f["deals"][0]["side"] == "SELL" and f["deals_from"] == "2026-12-22" and f["shorts"] == [] and f["short_days"] == 1
    assert nse_files.stock_facts("CHAMBLFERT.NS")["shorts"] == [{"day": "2026-12-21", "qty": 25.0}]
    from web.templating import templates
    html = templates.env.from_string('{% from "_nse_tags.html" import nse_tags as n %}{{ n(tags) }}').render(tags=nse_files.tags_for(["KAYNES.NS"])["KAYNES.NS"])
    assert 'data-nse-tag="F&amp;O ban"' in html
    card = SimpleNamespace(has_data=False, segments=[], held=None, last_scan=None, valuation=None, notes=[], volume_gates=None, pre_rise=None)
    src = templates.env.loader.get_source(templates.env, "chart.html")[0]
    body = src[src.index("{% if nse_facts %}"):src.index("{% for n in card.notes %}")]
    page = templates.env.from_string(body).render(nse_facts=f, card=card)
    assert "9.5% of the limit" in page and "<b>SELL</b> 1,000 at ₹3,000.50 · FUND, ONE" in page
    assert "none of the watch lists, no price band under 20%, no F&amp;O ban." in page and "Not known today" not in page
    for name in ("scan.html", "positions.html"):
        s = templates.env.loader.get_source(templates.env, name)[0]
        assert 'import nse_tags as nse_tag_list' in s and "nse_tag_list((nse_tags or {}).get(" in s


def test_the_card_never_says_none_of_a_list_it_does_not_have(world, nse, monkeypatch):
    nse.files["fo_secban.csv"], nse.files["sec_list.csv"] = None, None
    world.run()
    from web.templating import templates
    src = templates.env.loader.get_source(templates.env, "chart.html")[0]
    body = src[src.index("{% if nse_facts %}"):src.index("{% for n in card.notes %}")]
    draw = lambda t: " ".join(re.sub(r"<[^>]+>", " ", templates.env.from_string(body).render(nse_facts=nse_files.stock_facts(t))).split())       # noqa: E731
    text = draw("KAYNES.NS")
    assert "none of the watch lists. Not known today: price bands, F&amp;O ban." in text and "no F&amp;O ban" not in text and "no price band" not in text
    row = {r["key"]: r for r in nse_files.source_rows(world.settings, datetime(2026, 12, 22, 22))}["nse_tags"]
    assert row["status"] == "PARTIAL" and row["error"] == "Not received for 2026-12-22: price bands, F&O ban."
    assert "insolvency" in draw("AGSTRA.NS") and "none of the watch lists" not in draw("AGSTRA.NS")


def test_yesterdays_ban_list_says_nothing_about_today(world, monkeypatch):
    world.run()
    assert "F&O ban" not in nse_files.stock_facts("KAYNES.NS")["missing"] and "no F&O ban" not in nse_files.stock_facts("KAYNES.NS")["none_of"]
    monkeypatch.setattr(nse_files, "_today", lambda: date(2026, 12, 24))
    f = nse_files.stock_facts("KAYNES.NS")
    assert f["missing"] == ["F&O ban"] and f["tags"] == [] and f["none_of"] == ["none of the watch lists", "no price band under 20%"]


def test_the_real_pages_carry_it(world, monkeypatch):
    from fastapi.testclient import TestClient

    from trading.paper import PaperPosition
    from web import auth
    from web.main import app
    world.run()
    monkeypatch.undo()                                                                      # the app's own book and settings from here on
    docs = dict(world.store)
    monkeypatch.setattr(db, "load_nse_days", lambda feed, limit, strict=False: [v for k, v in docs.items() if k[0] == feed][:limit])
    monkeypatch.setattr(nse_files, "_today", lambda: TODAY)
    monkeypatch.setattr(nse_files, "_CACHE", {})
    p = state.portfolio()
    monkeypatch.setattr(p, "positions", {"KAYNES.NS": PaperPosition(
        ticker="KAYNES.NS", qty=1, entry_price=100.0, entry_date=datetime(2026, 9, 1), sector="IT", peak_price=100.0,
        entry_score=70.0, reasoning="fixture", mode="nifty200_momentum", stop_price=95.0, target_price=130.0)})
    monkeypatch.setattr(p, "last_scan_picks", [{"ticker": "AGSTRA.NS", "score": 70.0, "last_close": 10.0, "reasoning": "fixture", "sector": "IT"}])
    with TestClient(app) as c:
        assert c.post("/login", data={"email": "owner@sourceborn.in", "password": auth._SEEDED_PWD}).status_code == 200
        pages = {u: c.get(u) for u in ("/positions", "/scan", "/chart/TCS", "/register", "/resources")}
    assert {u: x.status_code for u, x in pages.items()} == dict.fromkeys(pages, 200)
    t = {u: x.text for u, x in pages.items()}
    assert 'data-nse-tag="F&amp;O ban"' in t["/positions"] and 'data-nse-tag="insolvency"' in t["/scan"]
    assert 'data-stock-card-nse="1"' in t["/chart/TCS"] and "FUND, ONE" in t["/chart/TCS"]
    assert 'data-fii-trades="2026-12-22"' in t["/register"] and "13,283" in t["/register"] and "-4,581" in t["/register"]
    assert t["/resources"].count("data-resource-used-by") >= 20 and "Not recorded</td>" not in t["/resources"] and "Bulk and block deals (NSE)" in t["/resources"]


def test_the_register_shows_bought_sold_and_held(world):
    world.run()
    from web.routes import register_routes as R
    pwoi = pd.DataFrame([{"date": "2026-12-22", "client_type": "FII", "fut_idx_long": 46137, "fut_idx_short": 150807}])
    got = R._fii_trades(pwoi)
    assert got["day"] == "2026-12-22" and got["rows"][0] == {"what": "index futures", "bought": 13283, "sold": 17864, "net": -4581, "long": 46137, "short": 150807}
    assert R._fii_trades(pwoi.assign(date="2026-12-21"))["rows"][0]["long"] is None and R._fii_trades(None)["held"] is False


def test_four_looks_a_day_are_booked():
    import inspect
    from web import scheduler
    assert "for _nh, _nm in ((8, 40), (12, 40), (19, 50), (21, 20)):" in inspect.getsource(scheduler.start_if_enabled) and nse_files.LAST_CHANCE == "12:40"


def test_the_sources_page_names_status_and_reader(world):
    world.run()
    led = world.settings
    led[nse_files.REPORT_KEY]["days"].update(cash="2026-12-22", oi="2026-12-22")
    at = lambda h, m=0, d=22: {r["key"]: r for r in nse_files.source_rows(led, datetime(2026, 12, d, h, m))}                         # noqa: E731
    assert {r["status"] for r in at(22).values()} == {"STORED"} and at(22)["nse_shorts"]["as_of"] == "2026-12-21"
    assert {r["status"] for r in at(20, 0, 23).values()} == {"STORED"} and {r["status"] for r in at(21, 30, 23).values()} == {"STALE"}
    assert {r["status"] for r in nse_files.source_rows(None, datetime(2026, 12, 22, 22))} == {"UNKNOWN"}
    assert {r["status"] for r in nse_files.source_rows({}, datetime(2026, 12, 22, 22))} == {"DATA_NEEDED"}
    view = resource_feed.resource_view()
    assert [s["key"] for s in view["sources"] if not s["used_by"]] == [] and {f"nse_{f}" for f in nse_files.FEEDS} <= {s["key"] for s in view["sources"]}


# ---------------------------------------------------------------- the two deal triggers
def _deal_world(sessions, rows=()):
    XP.set_deals_reader(lambda: [{"day": d, "rows": [r for r in rows if r[1] == d]} for d in sessions])
    XP.forget_deals()


def _sessions(n, end=DAY):
    from trading.corporate_actions import recent_sessions
    return sorted(recent_sessions(end, n))


def _read(sym="TCS"):
    ps = XP.PanelSet(["TCS.NS"], sources=("deals",))
    return ps.externals_at(f"{sym}.NS", None)


def test_the_deal_triggers_wait_for_a_full_window(world):
    window = [d for d in _sessions(20) if d >= (DAY - timedelta(days=20)).isoformat()]
    buy = ["bulk", window[-1], "TCS", "BUY", 100.0, 1.0, "X"]
    _deal_world(window[1:], [buy])
    sx = _read()
    assert sx.deal_buy_recent is None and sx.bulk_rows == 1 and any(f"counting from {window[1]}: {len(window) - 1} of the {len(window)} sessions" in m for m in sx.missing())
    _deal_world(window, [buy])
    assert _read().deal_buy_recent is True and _read().deal_sell_recent is False and _read("INFY").deal_buy_recent is False
    _deal_world(window, [buy, ["bulk", window[-2], "TCS", "SELL", 300.0, 1.0, "Y"], ["block", window[-2], "TCS", "BUY", 9e9, 1.0, "Z"]])
    assert _read().deal_sell_recent is True and _read().deal_buy_recent is False


def test_a_study_stock_counts_todays_deals_not_julys(world):
    """The price panel of the study stocks ends in July; the deals must not."""
    window = [d for d in _sessions(20) if d >= (DAY - timedelta(days=20)).isoformat()]
    name = "ABB"
    before = XP.PanelSet([f"{name}.NS"], sources=("panel", "deals")).externals_at(f"{name}.NS", None)
    assert before.asof < "2026-08" and before.deals_cover is None
    _deal_world(window, [["bulk", window[-1], name, "BUY", 100.0, 1.0, "X"]])
    sx = XP.PanelSet([f"{name}.NS"], sources=("panel", "deals")).externals_at(f"{name}.NS", None)
    assert sx.deal_buy_recent is True and sx.asof == before.asof


def test_the_register_says_how_far_the_count_is(world):
    window = [d for d in _sessions(20) if d >= (DAY - timedelta(days=20)).isoformat()]
    _deal_world(window[-3:])
    assert XP.deal_summary("TCS")["cover"] == (3, len(window), window[-3]) and RV._cover_note(XP.deal_summary("TCS")) == f"; counting from {window[-3]}: 3 of {len(window)} sessions stored"
    _deal_world(window)
    assert RV._cover_note(XP.deal_summary("TCS")) == ""


def test_the_past_and_a_failed_read_stay_as_they_were(world, monkeypatch):
    old = XP.PanelSet(["TCS.NS"], sources=("deals",))
    before = old.externals_at("TCS.NS", pd.Timestamp("2026-07-31"))
    _deal_world(_sessions(20))
    now = XP.PanelSet(["TCS.NS"], sources=("deals",)).externals_at("TCS.NS", pd.Timestamp("2026-07-31"))
    assert (now.deal_buy_recent, now.deals_capped, now.bulk_rows) == (before.deal_buy_recent, before.deals_capped, before.bulk_rows) and now.deals_cover is None
    def half():
        yield {"day": "2026-12-22", "rows": []}
        raise OSError
    XP.set_deals_reader(half)
    XP.forget_deals()
    assert _read().deals_cover is None and XP._deal_days == set()
    _deal_world(_sessions(20))
    clock = {"t": 1000.0}
    monkeypatch.setattr(XP.time, "monotonic", lambda: clock["t"])
    good = XP._DEALS_READER
    XP.set_deals_reader(half); XP.forget_deals(); _read()
    XP.set_deals_reader(good)                                                          # the database is back
    assert _read() and XP._deal_days == set()                                          # not asked on every page
    clock["t"] += 601
    assert XP.deal_summary("TCS")["asof"] == "2026-12-22" and len(XP._deal_days) == 20


def test_threads_wait_for_the_whole_answer(world):
    import threading
    calls, go = [], threading.Event()
    def slow():
        calls.append(1); go.wait(5)
        return [{"day": d, "rows": []} for d in _sessions(20)]
    XP.set_deals_reader(slow); XP.forget_deals()
    out = []
    ts = [threading.Thread(target=lambda: out.append((XP._load_deals() is not None, len(XP._deal_days)))) for _ in range(4)]
    [t.start() for t in ts]; go.set(); [t.join(5) for t in ts]
    assert calls == [1] and out == [(True, 20)] * 4


def test_a_new_day_reaches_the_next_reader(world):
    XP.set_deals_reader(nse_files.stored_deals)
    XP.forget_deals()
    assert XP.deal_summary("AARNAV")["cover"] is None
    world.run()
    assert XP.deal_summary("AARNAV")["bulk_net_qty"] == 313000 and XP.deal_summary("AARNAV")["asof"] == "2026-12-22"


def test_nothing_that_trades_reads_these_files():
    import inspect
    from trading import danger, engine, risk, scoring
    for m in (engine, risk, scoring, danger):
        assert "nse_files" not in inspect.getsource(m) and "nse_daily" not in inspect.getsource(m)
    assert "T12W_0111" not in danger.VERIFIED and "T12W_0112" not in danger.VERIFIED and TR
    assert "set_deals_reader(stored_deals)" in inspect.getsource(state._bootstrap)
