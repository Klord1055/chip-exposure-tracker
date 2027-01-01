"""Chip Exposure Tracker known-answer evals: small cases with answers worked out by hand.

    python evals/run_evals.py            score every case, exit 1 if any check fails
    python evals/run_evals.py --swap     control: each case against the next case's answers must FAIL
    python evals/run_evals.py --mutants  control: each planted bug in tracker/model.py or tracker/live.py must be caught
    python evals/run_evals.py --perturb  control: every numeric answer nudged by 0.1% must FAIL
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import signal
import sys
import types
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
MODEL_FILE = ROOT / "tracker" / "model.py"
CASES_FILE = ROOT / "evals" / "cases.json"
TOL = 1e-6
CASE_SECONDS = 5


def load_model(source: str | None = None) -> types.ModuleType:
    mod = types.ModuleType("tracker_model_under_test")
    sys.modules[mod.__name__] = mod
    exec(compile(source or MODEL_FILE.read_text(), str(MODEL_FILE), "exec"), mod.__dict__)
    return mod


LIVE_FILE = ROOT / "tracker" / "live.py"


def load_live(source: str | None = None) -> types.ModuleType:
    mod = types.ModuleType("tracker_live_under_test")
    sys.modules[mod.__name__] = mod
    exec(compile(source or LIVE_FILE.read_text(), str(LIVE_FILE), "exec"), mod.__dict__)
    return mod


def frame(rows):
    return pd.DataFrame([{k: (float(v) if v == "inf" else v) for k, v in r.items()} for r in rows])


def scen(M, s):
    return M.Scenario("test", *s, "")


def outputs(M, case: dict, L=None) -> dict:
    kind, L = case["kind"], L or load_live()
    if kind == "exposure":
        t = M.exposure_table(M.clean(frame(case["rows"])))
        return {"order": t["company"].tolist(), "china_revenue_bn": t["china_revenue_bn"].tolist(), "tier": t["tier"].tolist()}
    if kind == "impact":
        df = M.clean(frame(case["rows"]))
        i = M.scenario_impact(df, scen(M, case["scenario"]), case["margin"], case["multiple"]).sort_values("company")
        return {"revenue_lost": float(i.revenue_lost_bn.sum()), "op_profit_lost": float(i.op_profit_lost_bn.sum()),
                "value_at_risk": float(i.value_at_risk_bn.sum()), "by_company_revenue_lost": i.revenue_lost_bn.tolist(),
                "by_company_pct": i.revenue_lost_pct.tolist(), "companies": len(df),
                "duplicates": len(df.attrs.get("duplicates", []))}
    if kind == "mc_full_loss":
        sims = M.monte_carlo(M.clean(frame(case["rows"])), M.Scenario("all", 1.0, 1.0, 0.0, ""), n=case["n"], sd=0.0)
        return {"min": float(sims.revenue_lost_bn.min()), "max": float(sims.revenue_lost_bn.max())}
    if kind == "mc_mean":
        sims = M.monte_carlo(M.clean(frame(case["rows"])), scen(M, case["scenario"]), n=case["n"], sd=case["sd"])
        return {"mean": float(sims.revenue_lost_bn.mean())}
    if kind == "recovery":
        return {"paths": [M.recovery_path(*c) for c in case["calls"]]}
    if kind == "breaking":
        b = M.breaking_point(M.clean(frame(case["rows"])), case["hit"])
        return {"order": b["company"].tolist(),
                "breaking_point": [x if np.isfinite(x) else "no limit" for x in b["breaking_point"]]}
    if kind == "clean":
        return {"kept": M.clean(frame(case["rows"]))["company"].tolist()}
    if kind == "stats":
        return M.summary_stats(pd.DataFrame({"revenue_lost_bn": case["values"]}))
    if kind == "live_latest":
        r = L.latest_annual_revenue(case["facts"]) or {}
        return {"value": r.get("value"), "end": r.get("end")}
    if kind == "live_apply":
        out = L.apply_live_revenue(frame(case["rows"]), case["live"], case["fx"])
        return {"revenue": out["annual_revenue_bn"].tolist(), "china_share": out["china_share"].tolist()}
    if kind == "trade":
        dates = pd.date_range("2020-01-01", periods=case["total"], freq="MS")
        vals = [case["before"]] * case["months_before"] + [case["after"]] * (case["total"] - case["months_before"])
        r = L.trade_change(pd.DataFrame({"date": dates, "value": vals}), case["since"])
        return {k: float(v) for k, v in r.items() if k in ("before", "now", "change")}
    raise ValueError(f"unknown case kind {kind}")


def close(expected, actual) -> bool:
    if isinstance(expected, list):
        return isinstance(actual, list) and len(expected) == len(actual) and all(close(e, x) for e, x in zip(expected, actual))
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        try:
            return math.isfinite(float(actual)) and abs(float(actual) - expected) <= TOL * max(1.0, abs(expected))
        except (TypeError, ValueError):
            return False
    return expected == actual


class Timeout(Exception):
    pass


def _alarm(signum, frame):
    raise Timeout(f"still running after {CASE_SECONDS} seconds")


def score(M, case: dict, expected: dict, L=None) -> list[tuple[str, bool, str]]:
    signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(CASE_SECONDS)
    try:
        out = outputs(M, case, L)
    except Exception as exc:
        return [("no_crash", False, f"{type(exc).__name__}: {exc}")]
    finally:
        signal.alarm(0)
    tol = case.get("tol")
    checks = []
    for k, v in expected.items():
        got = out.get(k, "no such field")
        passed = k in out and (abs(float(got) - v) <= tol if tol is not None else close(v, got))
        checks.append((k, passed, f"expected {v}, got {got}"))
    return checks


def cases() -> list[dict]:
    return json.loads(CASES_FILE.read_text())


def run_suite(M=None, L=None) -> list[tuple[str, list]]:
    M = M or load_model()
    return [(c["name"], score(M, c, c["expected"], L)) for c in cases()]


def run_swaps(M=None) -> list[tuple[str, list]]:
    M, cs = M or load_model(), cases()
    return [(f"{c['name']} vs {cs[(i + 1) % len(cs)]['name']}", score(M, c, cs[(i + 1) % len(cs)]["expected"]))
            for i, c in enumerate(cs)]


def ok(checks) -> bool:
    return bool(checks) and all(passed for _, passed, _ in checks)


def perturbations(case: dict):
    """Every numeric answer nudged one at a time: by 0.1%, or by the case tolerance plus 0.001 where a case sets one."""
    step = case.get("tol")

    def nudge(v):
        if step is not None:
            return v + step + 0.001
        return v + (abs(v) * 0.001 if v else 0.001)
    for k, v in case["expected"].items():
        if isinstance(v, list) and v and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v):
            yield k, {**case["expected"], k: [nudge(v[0])] + v[1:]}
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            yield k, {**case["expected"], k: nudge(v)}


def run_perturbations(M=None) -> list[tuple[str, str]]:
    M = M or load_model()
    return [(c["name"], k) for c in cases() for k, wrong in perturbations(c) if ok(score(M, c, wrong))]


def fingerprint(results) -> str:
    return hashlib.sha256(json.dumps(results, default=str).encode()).hexdigest()


MUTANTS = {
    "China revenue ignores the share": ('out["china_revenue_bn"] = out["annual_revenue_bn"] * out["china_share"]',
                                        'out["china_revenue_bn"] = out["annual_revenue_bn"]'),
    "segments swapped": ('scen.loss_designer if segment == "Chip designer" else scen.loss_equipment',
                         'scen.loss_equipment if segment == "Chip designer" else scen.loss_designer'),
    "value at risk skips tax": ("* (1 - 0.15) * multiple", "* multiple"),
    "recovery reaches full only after the last year": ("recapture * (y - 1) / (years - 1)", "recapture * (y - 1) / years"),
    "High tier stretched to 45%": ("[-0.01, 0.10, 0.25, 0.40, 1.0]", "[-0.01, 0.10, 0.25, 0.45, 1.0]"),
    "breaking point inverted": ("revenue_hit / out[\"china_share\"]", "out[\"china_share\"] / revenue_hit"),
    "simulation ignores company size": ('rev += r["annual_revenue_bn"] * share * draws', "rev += share * draws"),
    "duplicates counted again": ("kept = out[~dup].reset_index(drop=True)", "kept = out.reset_index(drop=True)"),
    "beta draws centre on one minus the rate": ("rng.beta(mean * k, (1 - mean) * k, n)", "rng.beta((1 - mean) * k, mean * k, n)"),
    "LIVE euros not converted": ("value *= float(usd_per_eur)", "value *= 1.0"),
    "LIVE picks the oldest year": ('> (best["end"], best["filed"])', '< (best["end"], best["filed"])'),
    "LIVE keeps quarter figures": ("if not 340 <= days <= 380", "if not 80 <= days <= 380"),
}


def run_mutants() -> dict[str, list[str]]:
    msrc, lsrc = MODEL_FILE.read_text(), LIVE_FILE.read_text()
    caught = {}
    for name, (old, new) in MUTANTS.items():
        src = lsrc if name.startswith("LIVE") else msrc
        if src.count(old) != 1:
            caught[name] = []
            print(f"MUTANT NOT PLANTED (code changed): {name}")
            continue
        if name.startswith("LIVE"):
            M, L = load_model(), load_live(src.replace(old, new))
        else:
            M, L = load_model(src.replace(old, new)), load_live()
        caught[name] = [n for n, checks in run_suite(M, L) if not ok(checks)]
    return caught


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--swap", action="store_true")
    ap.add_argument("--mutants", action="store_true")
    ap.add_argument("--perturb", action="store_true")
    args = ap.parse_args(argv)
    if args.perturb:
        total = sum(len(list(perturbations(c))) for c in cases())
        blind = run_perturbations()
        for name, k in blind:
            print(f"BLIND  {name}: {k} still passes when its answer is slightly off")
        print(f"Perturbed answers: {total - len(blind)}/{total} rejected")
        return 1 if blind else 0
    if args.mutants:
        caught = run_mutants()
        for m, hit in caught.items():
            print(f"{'CAUGHT' if hit else 'MISSED'}  {m}: {', '.join(hit) or 'no case failed'}")
        missed = sum(1 for v in caught.values() if not v)
        print(f"\nMutation score: {len(caught) - missed}/{len(caught)} planted bugs caught")
        return 1 if missed else 0
    results = run_swaps() if args.swap else run_suite()
    for name, checks in results:
        print(f"{'PASS' if ok(checks) else 'FAIL'}  {name}: {sum(p for _, p, _ in checks)}/{len(checks)} checks")
        if not args.swap:
            for n, p, d in checks:
                if not p:
                    print(f"      x {n}: {d}")
    if args.swap:
        vacuous = [n for n, c in results if ok(c)]
        print(f"\nSwap control: {len(results) - len(vacuous)}/{len(results)} swapped pairs failed as they must")
        return 1 if vacuous else 0
    total = sum(len(c) for _, c in results)
    passed = sum(p for _, c in results for _, p, _ in c)
    print(f"\nScore: {passed}/{total} checks, {sum(ok(c) for _, c in results)}/{len(results)} cases. "
          f"Fingerprint {fingerprint(results)[:12]}")
    return 0 if all(ok(c) for _, c in results) else 1


if __name__ == "__main__":
    sys.exit(main())
