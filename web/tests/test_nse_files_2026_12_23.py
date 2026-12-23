"""Rows D1, D31, D32, D45: NSE's evening files. The samples below are cut from the
real files of 22 Dec 2026."""
import io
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
    t = got["tags"]
    assert t["AGSTRA"] == ["GSM 0", "insolvency", "BZ series", "band 5%"] and t["AAATECH"] == ["ASM I"]
    assert t["GLFL"] == ["ASM IV", "ASM short-term II"] and t["21STCENMGM"] == ["ESM I"] and t["PLDG"] == ["pledge watch", "leaves F&O"]
    assert t["KAYNES"] == ["F&O ban"] and t["AMBUJACEM"] == ["F&O ban"] and t["LGHL"] == ["band 10%"] and "ZTWO" not in t and "FILL1" not in t
    assert got["limits"] == {"AMBUJACEM": 90.2, "TCS": 9.5} and (got["day"], got["ban_day"], len(got["parts"])) == ("2026-12-22", "2026-12-23", 4)


@pytest.mark.parametrize("name,bad,parts", [
    ("sec_list.csv", None, 3), ("sec_list.csv", "Symbol,Series,Security Name,Band,Remarks\nA,EQ,A,5,-\n", 3),
    ("fo_secban.csv", None, 3), ("fo_secban.csv", "Securities in Ban For Trade Date 22-DEC-2026:\n1,OLDBAN\n", 3),
    ("combineoi_22122026.zip", b"not a zip", 3), ("combineoi_22122026.zip", None, 3)])
def test_a_missing_part_is_missing_not_empty(nse, name, bad, parts):
    nse.files[name] = bad
    got = ND.surveillance(DAY, nse.get)
    assert len(got["parts"]) == parts and "OLDBAN" not in got["tags"] and (got["ban_day"] == "") == (name == "fo_secban.csv")


@pytest.mark.parametrize("bad", [None, "<html>no</html>", "\n".join([HEAD, _reg("ONE")]), "keep"])
def test_a_wrong_watch_file_gives_nothing(nse, bad):
    text = nse.files["REG1_IND221226.csv"]
    nse.files["REG1_IND221226.csv"] = text.replace(",ESM,", ",NEW,").replace("Status", "ESM status") if bad == "keep" else bad
    assert ND.surveillance(DAY, nse.get) is None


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
    monkeypatch.setattr(state, "portfolio", lambda: w.p)
    monkeypatch.setattr(nse_files, "_CACHE", {})
    monkeypatch.setattr(nse_files, "_today", lambda: TODAY)
    get = lambda url: (w.asked.append(url.rsplit("/", 1)[-1]), nse.get(url))[1]                                    # noqa: E731
    w.src = SimpleNamespace(surveillance=lambda d: ND.surveillance(d, get), deals=lambda: ND.deals(get),
                            short_selling=lambda d: ND.short_selling(d, get), participant_trades=lambda d: ND.participant_trades(d, get))
    w.run = lambda where="21:20", today=DAY: nse_files.run(where, today, w.src)
    XP.set_deals_reader(None)
    yield w
    XP.set_deals_reader(None)
    XP.forget_deals()


def test_one_evening_is_stored_once(world):
    rep = world.run()
    assert sorted(world.store) == [("deals", "2026-12-22"), ("shorts", "2026-12-21"), ("tags", "2026-12-22"), ("trades", "2026-12-22")]
    assert rep["days"] == {"tags": "2026-12-22", "deals": "2026-12-22", "shorts": "2026-12-21", "trades": "2026-12-22"} == world.settings[nse_files.REPORT_KEY]["days"]
    world.asked.clear()
    assert world.run()["saved"] == [] and not any("REG1" in x or "_22122026" in x for x in world.asked)
    assert world.run("08:40", TODAY)["saved"] == [] and world.p.decision_journal == []


def test_a_file_that_was_still_growing_is_read_again(world, nse):
    ban, bulk = nse.files["fo_secban.csv"], nse.files["bulk.csv"]
    nse.files["fo_secban.csv"], nse.files["bulk.csv"] = None, "\n".join(bulk.split("\n")[:2]) + "\n"
    world.run("19:50")
    assert len(world.store[("deals", "2026-12-22")]["rows"]) == 2 and len(world.store[("tags", "2026-12-22")]["parts"]) == 3
    nse.files["fo_secban.csv"], nse.files["bulk.csv"] = ban, bulk
    assert sorted(world.run()["saved"]) == ["deals 2026-12-22", "tags 2026-12-22"]
    nse.files["fo_secban.csv"], nse.files["bulk.csv"] = None, "\n".join(bulk.split("\n")[:2]) + "\n"              # a poorer copy replaces nothing
    assert world.run()["saved"] == [] and len(world.store[("deals", "2026-12-22")]["rows"]) == 3


def test_a_poorer_or_older_list_replaces_nothing(world, nse):
    nse.files["fo_secban.csv"] = None
    world.run("19:50")
    nse.files["sec_list.csv"] = None
    assert not any(x.startswith("tags") for x in world.run()["saved"]) and len(world.store[("tags", "2026-12-22")]["parts"]) == 3
    old = nse.files.pop("REG1_IND221226.csv")
    nse.files["REG1_IND211226.csv"] = old                                          # tonight's list no longer answers: yesterday's is not taken
    assert not any(x.startswith("tags") for x in world.run()["saved"]) and ("tags", "2026-12-21") not in world.store


def test_the_morning_run_takes_last_evenings_files(world):
    assert "tags 2026-12-22" in world.run("08:40", TODAY)["saved"] and world.p.decision_journal == []


def test_a_lost_day_of_deals_is_said_once_it_is_lost(world, nse):
    nse.files["bulk.csv"] = None
    world.run()
    assert world.p.decision_journal == []
    world.run("08:40", TODAY)
    line = world.p.decision_journal[-1]
    assert line["action"] == "DATA_REFRESH_NSE_FILES" and "deals of 2026-12-22 were not received" in line["why"]


def test_it_never_raises_and_claims_nothing(world, monkeypatch):
    world.refuse = True
    rep = world.run()
    assert rep["saved"] == [] and rep["days"]["deals"] == "" and len(rep["refused"]) == 4
    monkeypatch.setattr(db, "load_nse_days", lambda feed, limit, strict=False: 1 / 0 if strict else [])
    assert world.run() == {}                                                        # a failed read is not an empty store
    monkeypatch.setattr(db, "load_nse_days", lambda *a, **k: 1 / 0)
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
    assert "9.5% of the limit" in page and "<b>SELL</b> 1,000 at ₹3,000.50 · FUND, ONE" in page and "none of the watch lists" in page
    for name in ("scan.html", "positions.html"):
        s = templates.env.loader.get_source(templates.env, name)[0]
        assert 'import nse_tags as nse_tag_list' in s and "nse_tag_list((nse_tags or {}).get(" in s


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


def test_the_sources_page_names_status_and_reader(world):
    world.run()
    led = world.settings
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


def test_the_past_and_a_failed_read_stay_as_they_were(world):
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
