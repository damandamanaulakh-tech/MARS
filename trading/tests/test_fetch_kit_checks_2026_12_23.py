"""Rows D25 and D26: the research data checker fails where it promises to, and the
cleaner keeps the raw file, the cleaned file and the rejections apart."""
import csv
import gzip
import importlib
import os
import sys
from datetime import date
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[2] / "research/tools/fetch_kit"
HEAD = "date,open,high,low,close,volume\n"
GOOD = "2026-12-21,100,110,90,105,1000\n2026-12-22,105,112,99,108,2000\n"


@pytest.fixture
def kit(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(KIT)); monkeypatch.chdir(tmp_path); monkeypatch.delenv("FETCH_OUT", raising=False)
    for n in ("verify_intake", "clean_intake"):
        sys.modules.pop(n, None)
    (tmp_path / "data/ohlcv_upstox").mkdir(parents=True)
    yield importlib.import_module("verify_intake"), importlib.import_module("clean_intake"), tmp_path
    for n in ("verify_intake", "clean_intake"):
        sys.modules.pop(n, None)


def _put(root, text, name="A.csv", folder="ohlcv_upstox"):
    p = root / "data" / folder / name
    p.parent.mkdir(exist_ok=True)
    p.write_text(HEAD + text)
    return p


def _verdict(v):
    try:
        v.main()
        return 0
    except SystemExit as e:
        return e.code


def test_clean_data_passes(kit):
    _put(kit[2], GOOD)
    assert _verdict(kit[0]) == 0 and not list(kit[2].glob("REJECTED_ROWS_*"))


@pytest.mark.parametrize("row,why", [
    ("2026-12-23,,110,90,100,5", "price missing"), ("2026-12-23,nan,nan,nan,nan,5", "price missing"), ("2026-12-23,inf,inf,1,2,5", "price missing"),
    ("2026-12-23,0,0,0,0,5", "zero or negative"), ("2026-12-23,-5,-1,-9,-3,5", "zero or negative"), ("2026-12-23,1,2,1,2,-5", "volume negative"),
    ("2026-12-23,1,2,1,2,", "volume negative or not"), ("2026-12-23,100,101,90,105,5", "does not hold")])
def test_an_impossible_row_fails_and_is_listed(kit, row, why):
    _put(kit[2], GOOD + row + "\n")
    assert _verdict(kit[0]) == 1
    rows = list(csv.reader(open(kit[2] / f"REJECTED_ROWS_{date.today().isoformat()}.csv")))
    assert len(rows) == 2 and rows[1][1] == "2026-12-23" and why in rows[1][-1]


def test_no_file_and_an_empty_file_fail(kit):
    assert _verdict(kit[0]) == 1
    _put(kit[2], "")
    assert _verdict(kit[0]) == 1


@pytest.mark.parametrize("bad,code", [(1, 0), (2, 1), (100, 1)])
def test_two_providers_that_disagree_fail(kit, bad, code):
    """The promise: more than 0.5% apart on more than 1% of the shared days."""
    days = [f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}" for i in range(100)]
    _put(kit[2], "".join(f"{d},100,100,100,100,5\n" for d in days))
    _put(kit[2], "".join(f"{d},1,1,1,{101 if i < bad else 100.4},5\n" for i, d in enumerate(days)), folder="ohlcv_kite")
    assert _verdict(kit[0]) == code
    rep = list(csv.reader(open(kit[2] / "CROSS_CHECK_REPORT.csv")))
    assert rep[1][0] == "A" and rep[1][4] == str(bool(code))


def test_a_missing_close_or_no_shared_day_is_a_disagreement(kit):
    _put(kit[2], GOOD)
    _put(kit[2], "2026-12-21,1,1,1,,5\n2026-12-22,1,1,1,108,5\n", folder="ohlcv_kite")
    assert _verdict(kit[0]) == 1
    _put(kit[2], "2020-01-01,1,1,1,1,5\n", folder="ohlcv_kite")
    assert _verdict(kit[0]) == 1


def test_raw_cleaned_and_rejected_stay_apart(kit, monkeypatch):
    v, c, root = kit
    raw = _put(root, GOOD + "2026-12-22,105,112,99,108,2000\n2026-12-23,3,2,1,1,5\n")
    before = raw.read_bytes()
    c.main("2026-12-23")
    assert raw.read_bytes() == before
    clean = root / "data/ohlcv_upstox_clean_2026-12-23/A.csv"
    assert [r["date"] for r in csv.DictReader(open(clean))] == ["2026-12-21", "2026-12-22"]
    log = root / "data/ohlcv_upstox_rejected.csv"
    first = log.read_text()
    assert first.count("\n") == 2 and "2026-12-23,A.csv,2026-12-23,3,2,1,1,5,high or low" in first
    c.main("2026-12-23"); c.main("2026-12-24")
    assert log.read_text() == first                                              # nothing lost, nothing twice
    _put(root, "2026-12-23,3,2,1,1,5\n", "B.csv")
    c.main("2026-12-25")
    assert log.read_text().startswith(first) and "2026-12-25,B.csv" in log.read_text()
    assert _verdict(v) == 1                                                      # B has no usable row left: an empty file
    (root / "data/ohlcv_upstox/B.csv").unlink(); c.main("2026-12-26")
    assert _verdict(v) == 0                                                      # the checker reads the newest cleaned folder


def test_a_new_download_is_not_passed_on_the_old_cleaned_copy(kit, capsys):
    v, c, root = kit
    raw = _put(root, GOOD); c.main("2026-12-15"); assert _verdict(v) == 0
    raw.write_text(HEAD + GOOD + "2026-12-23,0,0,0,0,5\n"); os.utime(raw, (1e9, 1e9))              # copied from another disk with its old date
    assert _verdict(v) == 1 and "clean_intake.py first" in capsys.readouterr().out
    c.main("2026-12-23"); assert _verdict(v) == 0
    extra = _put(root, GOOD, "BBB.csv"); assert _verdict(v) == 1 and "BBB.csv" in capsys.readouterr().out
    extra.unlink(); assert _verdict(v) == 0
    kept = root / "data/ohlcv_upstox_clean_2026-12-23/raw_files.json"; said = kept.read_text(); kept.unlink()
    assert _verdict(v) == 1; kept.write_text(said); assert _verdict(v) == 0      # a copy that does not say what it was made from
    raw.unlink(); assert _verdict(v) == 0                                        # the raw files were moved to another disk
    assert "Next: python clean_intake.py" in (KIT / "fetch_upstox_ohlcv.py").read_text()


def test_a_cleaning_that_stops_leaves_the_whole_copy_as_the_newest(kit, capsys):
    v, c, root = kit
    _put(root, GOOD); c.main("2026-12-22")
    cut = root / "data/ohlcv_upstox/B.csv.gz"
    cut.write_bytes(gzip.compress((HEAD + GOOD * 50).encode())[:60])
    with pytest.raises(EOFError):
        c.main("2026-12-23")
    assert not (root / "data/ohlcv_upstox_clean_2026-12-23").exists() and _verdict(v) == 1        # the cut file is not in any copy
    cut.unlink(); capsys.readouterr(); assert _verdict(v) == 0
    assert "Reading data/ohlcv_upstox_clean_2026-12-22\n" in capsys.readouterr().out             # never the half-written one
    c.main("2026-12-23"); assert not list(root.glob("data/*_unfinished"))
    (root / "data/ohlcv_upstox/A.csv").unlink()
    with pytest.raises(SystemExit) as e:                                         # nothing to read: the good copy stays
        c.main("2026-12-23")
    assert e.value.code == 1 and (root / "data/ohlcv_upstox_clean_2026-12-23/A.csv").exists()


def test_a_blank_date_and_a_repeated_day_are_listed(kit):
    v, c, root = kit
    _put(root, GOOD + ",100,110,90,105,5\n2026-13-45,100,110,90,105,5\n2026-12-22,1,2,1,2,5\n2026-12-20,1,2,1,2,5\n")
    _put(root, ",100,110,90,105,5\n", "ONLY.csv")
    assert _verdict(v) == 1
    got = [(r[1], r[-1]) for r in csv.reader(open(root / f"REJECTED_ROWS_{date.today().isoformat()}.csv"))][1:]
    assert got == [("", "date missing or unreadable"), ("2026-13-45", "date missing or unreadable"), ("2026-12-22", "a day already in the file"),
                   ("2026-12-20", "earlier than the row above"), ("", "date missing or unreadable")]
    c.main("2026-12-23")
    assert [r["date"] for r in csv.DictReader(open(root / "data/ohlcv_upstox_clean_2026-12-23/A.csv"))] == ["2026-12-20", "2026-12-21", "2026-12-22"]


def test_a_conflict_is_settled_by_the_day_before(kit):
    """20 Dec: 100. 21 Dec: 101 or 200. 22 Dec: 200, which nobody knew on the 21st."""
    c, row = kit[1], lambda d, x: {"date": d, "open": x, "high": x, "low": x, "close": x, "volume": "5"}
    keep, out, echoes, conflicts = c.clean_rows([row("2026-12-20", "100"), row("2026-12-21", "200"), row("2026-12-21", "101"), row("2026-12-22", "200")])
    assert [r["close"] for r in keep] == ["100", "101", "200"] and [(r["close"], w) for r, w in out] == [("200", "conflicting rows, further from the day before")]
    keep, out, _e, _c = c.clean_rows([row("2026-12-21", "200"), row("2026-12-21", "101"), row("2026-12-22", "200")])
    assert [r["close"] for r in keep] == ["200"] and len(out) == 2 and "no earlier day" in out[0][1]
    keep, out, echoes, conflicts = c.clean_rows([row("2026-12-21", "100"), row("2026-12-21", "100.1"), row("2026-12-21", "100")])
    assert (len(keep), out, echoes, conflicts) == (1, [], 2, 0)


def test_packed_files_and_dates_out_of_order(kit):
    v, c, root = kit
    with gzip.open(root / "data/ohlcv_upstox/Z.csv.gz", "wt") as f:
        f.write(HEAD + "2026-12-22,105,112,99,108,2000\n2026-12-21,100,110,90,105,1000\n")
    assert _verdict(v) == 1
    c.main("2026-12-23")
    with gzip.open(root / "data/ohlcv_upstox_clean_2026-12-23/Z.csv.gz", "rt") as f:
        assert [r["date"] for r in csv.DictReader(f)] == ["2026-12-21", "2026-12-22"]
    assert _verdict(v) == 0 and os.path.exists(root / "DATA_INTAKE_REPORT.csv")
