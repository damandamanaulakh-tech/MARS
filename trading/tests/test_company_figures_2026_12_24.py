"""Shipment set 2, part 7 (rows P17 P22 P23 B5): the study of company figures reads its inputs as its plan says."""
import importlib.util
import json
from pathlib import Path

import pandas as pd
import pytest

HERE = Path(__file__).resolve().parents[2] / "research" / "company_figures_2026_12_24"


@pytest.fixture(scope="module")
def run():
    spec = importlib.util.spec_from_file_location("company_figures_run", HERE / "run.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.mark.parametrize("line, want", [
    ("Interim Dividend - Rs 19 Per Share Special Dividend - Rs 10 Per Share", [19]),
    ("Special Dividend Rs -4 Per Share/Interim Dividend Rs - 6 Per Share", [6]),
    ("Final Dividend Rs10/- Per Share/Interim Dividend Rs5.50/- Per Share/Special Dividend Rs2/- Per Share", [10, 5.5]),
    ("Special Interim Dividend - Rs 5/- Per Share", []),
    ("Bonus 1:1/Interim Dividend Re 1 Per Share", [1]),
    ("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share", []),
])
def test_a_special_dividend_is_left_out_and_the_regular_one_beside_it_counts(run, line, want):
    assert run.regular(line) == want


def test_dividends_are_on_todays_share_basis(run):
    hul, infy = run.dividends("HINDUNILVR.NS"), run.dividends("INFY.NS")
    assert [hul[y] for y in range(2020, 2027)] == [24, 28, 32, 36, 40, 43, 43]        # never cut; Rs 10 special of November 2024 left out
    assert infy[2018] == pytest.approx(13.875)                                  # Rs 14.75 and Rs 13 before the 1:1 bonus of 2018


def test_a_year_counts_only_sixty_days_after_its_end(run):
    days = [d for d, *_ in run.years("SAIL.NS", 100.0)]
    assert days == sorted(days) and pd.Timestamp("2024-05-30") in days and all((d - pd.Timedelta(days=60)).is_month_end for d in days)
    assert run.last([(pd.Timestamp("2024-05-30"), 1)], pd.Timestamp("2024-05-29")) is None


def test_the_result_says_that_no_rule_passes():
    said = json.loads((HERE / "verdict.json").read_text())
    assert set(said) == {f"C0{k}" for k in range(1, 7)} and not [v for v in said.values() if v.startswith("PASS")]
