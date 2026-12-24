"""Stress inputs: random baskets, extreme loss rates, repeated companies, hostile names and broken live data."""
import sys
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracker.export import safe_csv
from tracker.live import apply_live_revenue, latest_annual_revenue
from tracker.model import (SCENARIOS, SEGMENTS, Scenario, breaking_point, clean, monte_carlo, recovery_path,
                           scenario_impact, summary_stats)

DATA = pd.read_csv(Path(__file__).resolve().parents[1] / "data" / "companies.csv")


def test_random_baskets_never_crash_or_go_infinite():
    rng = np.random.default_rng(3)
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        for i in range(150):
            n = int(rng.integers(1, 40))
            df = pd.DataFrame({"company": [f"C{j}" for j in range(n)], "ticker": [f"T{j}" for j in range(n)],
                               "segment": rng.choice(SEGMENTS, n),
                               "annual_revenue_bn": rng.choice([1e-9, 0.5, 50, 1e6], n) * rng.uniform(.5, 2, n),
                               "china_share": rng.choice([0, 1, .001, .4], n) * rng.uniform(0, 1, n)})
            s = Scenario("r", rng.uniform(0, 1), rng.uniform(0, 1), rng.uniform(0, 1), "")
            d = clean(df)
            imp = scenario_impact(d, s, rng.uniform(.2, .7), rng.uniform(10, 50))
            assert np.isfinite(imp[["revenue_lost_bn", "op_profit_lost_bn", "value_at_risk_bn"]].to_numpy(float)).all()
            breaking_point(d, rng.uniform(.01, .2))
            for r in imp.revenue_lost_bn:
                assert np.isfinite(recovery_path(r, s.recapture)).all()
            st = summary_stats(monte_carlo(d, s, n=500, sd=rng.uniform(0, .4), seed=i))
            assert np.isfinite(list(st.values())).all()


@pytest.mark.parametrize("rate", [0.0001, 0.5, 0.9999, 1.0])
def test_extreme_loss_rates_simulate(rate):
    sims = monte_carlo(DATA, Scenario("x", rate, rate, 0.5, ""), n=2000)
    assert np.isfinite(sims.to_numpy()).all() and (sims.revenue_lost_bn >= 0).all()


def test_the_same_company_added_many_times_is_counted_once():
    s = SCENARIOS["Full decoupling"]
    base = scenario_impact(clean(DATA), s).revenue_lost_bn.sum()
    tripled = pd.concat([DATA, DATA, DATA.assign(company=DATA["company"].str.upper() + " ", ticker=None)], ignore_index=True)
    d = clean(tripled)
    assert len(d) == len(DATA) and len(d.attrs["duplicates"]) == 2 * len(DATA)
    assert scenario_impact(d, s).revenue_lost_bn.sum() == pytest.approx(base)
    assert monte_carlo(d, Scenario("all", 1, 1, 0, ""), n=100, sd=0).revenue_lost_bn.max() == pytest.approx(
        clean(DATA).eval("annual_revenue_bn * china_share").sum())


def test_recovery_with_one_year_is_the_year_one_loss():
    assert recovery_path(8.0, 0.5, years=1) == [8.0]


def test_hostile_company_names_cannot_run_as_formulas_in_downloads():
    h = pd.DataFrame({"company": ['=cmd|" /C calc"!A0', "+1+1", "@SUM(A1)", "Fine Co"], "ticker": list("ABCD"),
                      "segment": "Equipment", "annual_revenue_bn": [1, 2, 3, 4], "china_share": [.1, .2, .3, .4]})
    out = pd.read_csv(pd.io.common.StringIO(safe_csv(scenario_impact(clean(h), SCENARIOS["Full decoupling"]))), dtype=str)
    assert not out["company"].str.startswith(("=", "+", "-", "@")).any()


def test_blank_editor_rows_are_left_out_quietly():
    editor = pd.DataFrame({"company": ["NVIDIA", None, ""], "ticker": [None, None, None],
                           "segment": ["Chip designer", None, None], "annual_revenue_bn": [130, None, None],
                           "china_share": [.13, None, None]})
    d = clean(editor)
    assert d["company"].tolist() == ["NVIDIA"] and d.attrs["duplicates"] == []


def test_a_broken_filing_row_does_not_hide_the_good_ones():
    facts = {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [
        {"start": "2023-01-01", "end": "2023-12-31", "val": 12e9, "form": "10-K", "filed": "2024-02-01"},
        {"start": "not a date", "end": "2024-12-31", "val": 1e12, "form": "10-K", "filed": "2025-02-01"},
        {"start": "2024-01-01", "end": "2024-12-31", "val": "n/a", "form": "10-K", "filed": "2025-02-01"},
        {"start": "2024-01-01", "end": "2024-12-31", "val": -5, "form": "10-K", "filed": "2025-02-01"}]}}}}}
    assert latest_annual_revenue(facts)["value"] == 12e9


def test_live_revenue_never_removes_a_company():
    live = {"NVDA": latest_annual_revenue({"facts": {"us-gaap": {"Revenues": {"units": {"USD": [
        {"start": "2024-01-01", "end": "2024-12-31", "val": 0, "form": "10-K", "filed": "2025-02-01"}]}}}}})}
    out = apply_live_revenue(DATA, {k: v for k, v in live.items() if v}, 1.08)
    assert len(clean(out)) == len(DATA)


def test_big_basket_simulates_in_seconds():
    big = pd.DataFrame({"company": [f"C{j}" for j in range(500)], "ticker": [f"T{j}" for j in range(500)],
                        "segment": "Equipment", "annual_revenue_bn": 10.0, "china_share": .3})
    start = time.time()
    monte_carlo(clean(big), SCENARIOS["Full decoupling"], n=25000)
    assert time.time() - start < 10


def test_simulation_repeats_exactly():
    s = SCENARIOS["Full decoupling"]
    assert np.array_equal(monte_carlo(DATA, s).to_numpy(), monte_carlo(DATA, s).to_numpy())


def test_same_name_with_different_tickers_is_kept():
    two = pd.DataFrame({"company": ["KLA", "KLA"], "ticker": ["KLAC", "KLAX"], "segment": ["Equipment", "Chip designer"],
                        "annual_revenue_bn": [10.0, 5.0], "china_share": [.4, .2]})
    assert len(clean(two)) == 2


def test_filing_rows_missing_value_or_date_filed_are_skipped():
    facts = {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [
        {"start": "2023-01-01", "end": "2023-12-31", "val": 12e9, "form": "10-K", "filed": "2024-02-01"},
        {"start": "2024-01-01", "end": "2024-12-31", "form": "10-K", "filed": "2025-02-01"},
        {"start": "2024-01-01", "end": "2024-12-31", "val": 13e9, "form": "10-K", "filed": None}]}}}}}
    assert latest_annual_revenue(facts)["value"] == 13e9


def test_tiny_live_revenue_keeps_the_filed_figure():
    out = apply_live_revenue(DATA, {"NVDA": {"value": 3e6, "unit": "USD", "end": "2024-12-31", "filed": "x"}}, 1.08)
    assert len(clean(out)) == len(DATA)
