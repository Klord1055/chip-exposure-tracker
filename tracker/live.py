"""Free live data, no API keys: SEC EDGAR company facts (latest annual revenue) and FRED (U.S. trade with
China, euro exchange rate). Parsing is separate from downloading so it can be tested offline. Every fetch
fails soft: callers get None and fall back to the saved filing figures."""
from __future__ import annotations

import io
import math
import os
import re
from datetime import date

import pandas as pd

SEC_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}"
# The SEC asks automated users to identify themselves with a name and contact email.
def sec_user_agent() -> str | None:
    """Return the operator-supplied SEC identity only when usable as one header."""
    contact = os.environ.get("SEC_USER_AGENT", "").strip()
    return contact if "@" in contact and contact.isascii() and contact.isprintable() else None


CIKS = {"NVDA": 1045810, "ASML": 937966, "AMAT": 6951, "LRCX": 707549, "KLAC": 319201}
REVENUE_TAGS = [("us-gaap", "Revenues", "USD"),
                ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax", "USD"),
                ("us-gaap", "SalesRevenueNet", "USD"),
                ("ifrs-full", "Revenue", "EUR")]
ANNUAL_FORMS = {"10-K", "20-F", "40-F"}
FRED_SERIES = {"EXPCH": "U.S. goods exports to China", "IMPCH": "U.S. goods imports from China",
               "DEXUSEU": "U.S. dollars per euro"}


def latest_annual_revenue(facts: dict) -> dict | None:
    """Most recent full fiscal year revenue in a company facts JSON. Looks across the common revenue tags
    and keeps only annual report figures that cover roughly twelve months."""
    best = None
    for taxonomy, tag, unit in REVENUE_TAGS:
        rows = facts.get("facts", {}).get(taxonomy, {}).get(tag, {}).get("units", {}).get(unit, [])
        for r in rows:
            if r.get("form") not in ANNUAL_FORMS or not r.get("start") or not r.get("end"):
                continue
            try:
                days = (date.fromisoformat(r["end"]) - date.fromisoformat(r["start"])).days
                value = float(r.get("val"))
            except (TypeError, ValueError):
                continue  # one malformed filing row should not hide the good ones
            if not 340 <= days <= 380 or not value > 0 or value == float("inf"):
                continue
            cand = dict(value=value, unit=unit, end=r["end"], filed=r.get("filed") or "",
                        form=r["form"], tag=tag)
            if best is None or (cand["end"], cand["filed"]) > (best["end"], best["filed"]):
                best = cand
    return best


def parse_fred_csv(text: str) -> pd.DataFrame:
    """FRED CSV to a date indexed series. Handles both the DATE and observation_date header styles and the
    '.' FRED uses for missing values."""
    df = pd.read_csv(io.StringIO(text))
    date_col = df.columns[0]
    val_col = df.columns[1]
    out = pd.DataFrame({"date": pd.to_datetime(df[date_col], errors="coerce"),
                        "value": pd.to_numeric(df[val_col], errors="coerce")}).dropna()
    return out.sort_values("date").reset_index(drop=True)


def apply_live_revenue(companies: pd.DataFrame, live: dict, usd_per_eur: float | None) -> pd.DataFrame:
    """Swap in live annual revenue where the SEC returned a newer figure. China shares are left as filed,
    because the SEC's free API does not break revenue out by country."""
    out = companies.reset_index(drop=True).copy()
    out["annual_revenue_bn"] = out["annual_revenue_bn"].astype(float)
    for i, row in out.iterrows():
        rev = live.get(str(row.get("ticker", "")))
        if not rev or rev.get("unit") not in ("USD", "EUR"):
            continue
        try:
            end = date.fromisoformat(rev["end"])
            value = float(rev["value"])
            if rev["unit"] == "EUR":
                value *= float(usd_per_eur)
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
        if not math.isfinite(value) or round(value / 1e9, 2) <= 0:
            continue
        # Compare at the precision of the saved filing label. A bare year
        # in the supplied annual table refers to the calendar year ending Dec.
        period = str(row.get("revenue_period", ""))
        match = re.match(r"FY ended ([A-Za-z]{3} [0-9]{4})", period)
        year = re.match(r"([0-9]{4})\b", period)
        prior = pd.to_datetime(match[1], format="%b %Y", errors="coerce") if match else None
        if prior is not None and pd.notna(prior) and (end.year, end.month) <= (prior.year, prior.month):
            continue
        if year and end.year <= int(year[1]):
            continue
        out.at[i, "annual_revenue_bn"] = round(value / 1e9, 2)
        label = f"FY ended {end:%b %Y}"
        if rev["unit"] == "EUR":
            label += f" (EUR at {float(usd_per_eur):.2f})"
        out.at[i, "revenue_period"] = label + ", live from SEC"
    out.index = companies.index
    return out


def trade_change(series: pd.DataFrame, since: str = "2022-10-01") -> dict | None:
    """Compare complete calendar years of monthly observations without bridging gaps."""
    if series is None or len(series) < 24:
        return None
    dates = pd.to_datetime(series["date"], errors="coerce")
    if dates.isna().any():
        return None
    values = pd.to_numeric(series["value"], errors="coerce")
    months = dates.dt.to_period("M")
    anchor = pd.Period(since, freq="M")

    def window(last):
        wanted = pd.period_range(end=last, periods=12, freq="M")
        mask = months.isin(wanted)
        block = values[mask]
        if len(block) != 12 or months[mask].nunique() != 12:
            return None
        if block.isna().any() or not all(math.isfinite(x) for x in block):
            return None
        return float(block.sum())

    before, now = window(anchor - 1), window(months.max())
    if before is None or before <= 0 or now is None:
        return None
    return dict(before=before, now=now, change=now / before - 1, through=dates.max())


# Network calls. Kept thin so the rest is testable without the internet.
def fetch_sec_revenue(ticker: str, timeout: float = 6.0) -> dict | None:
    try:
        identity = sec_user_agent()
        if not identity:
            return None
        import requests
        headers = {"User-Agent": identity, "Accept-Encoding": "gzip, deflate"}
        r = requests.get(SEC_URL.format(cik=CIKS[ticker]), headers=headers, timeout=timeout)
        r.raise_for_status()
        return latest_annual_revenue(r.json())
    except Exception:  # noqa: BLE001  any failure means fall back to filed figures
        return None


BROWSER_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                 "Chrome/124.0 Safari/537.36", "Accept": "text/csv,text/plain,*/*"}
ECB_URL = "https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A?lastNObservations=1&format=csvdata"


def fetch_fred(series: str, timeout: float = 6.0) -> pd.DataFrame | None:
    try:
        import requests
        r = requests.get(FRED_URL.format(series=series), timeout=timeout, headers=BROWSER_HEADERS)
        r.raise_for_status()
        out = parse_fred_csv(r.text)
        return out if len(out) else None
    except Exception:  # noqa: BLE001
        return None


def parse_ecb_fx(text: str) -> float | None:
    """Latest USD per EUR from the ECB's csvdata format (OBS_VALUE column)."""
    df = pd.read_csv(io.StringIO(text))
    if "OBS_VALUE" not in df.columns or df.empty:
        return None
    v = pd.to_numeric(df["OBS_VALUE"], errors="coerce").dropna()
    return float(v.iloc[-1]) if len(v) else None


def fetch_ecb_fx(timeout: float = 6.0) -> float | None:
    try:
        import requests
        r = requests.get(ECB_URL, timeout=timeout, headers=BROWSER_HEADERS)
        r.raise_for_status()
        return parse_ecb_fx(r.text)
    except Exception:  # noqa: BLE001
        return None


def load_snapshot(path) -> dict:
    """Saved copy of the FRED trade series, used when FRED cannot be reached. The first line is a comment
    that holds the pull date and the euro rate."""
    with open(path) as f:
        header = f.readline()
        df = pd.read_csv(f, parse_dates=["date"])
    fx = float(header.rsplit(":", 1)[1]) if ":" in header else None
    series = {s: df[["date", s]].rename(columns={s: "value"}) for s in ("EXPCH", "IMPCH")}
    return dict(series=series, fx=fx, through=df["date"].max())
