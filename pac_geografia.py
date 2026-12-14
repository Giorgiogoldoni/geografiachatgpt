#!/usr/bin/env python3
"""PAC date-of-month sensitivity for country and regional geographic ETFs."""
from __future__ import annotations
import json, math, warnings
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parent
UNIVERSE = ROOT / "data" / "geografia_index_user_53.csv"
OUT = ROOT / "pac-geografia.json"
DAYS = [1, 5, 10, 15, 20, 25, "ULTIMO"]
HORIZONS = [12, 24, 36, 60, 120]
MONTHLY_EUR = 300.0
MIN_OBS = 252

def symbol_for(ticker):
    s = str(ticker or "").strip()
    if not s:
        return ""
    return s + ".MI" if "." not in s else s

def download(symbols):
    symbols = sorted(set(s for s in symbols if s))
    if not symbols:
        return pd.DataFrame()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        raw = yf.download(symbols, period="max", auto_adjust=True, progress=False,
                          threads=True, group_by="column")
    if raw is None or raw.empty:
        return pd.DataFrame()
    if isinstance(raw.columns, pd.MultiIndex):
        lvl = list(raw.columns.get_level_values(0))
        key = "Close" if "Close" in lvl else None
        prices = raw[key] if key else pd.DataFrame()
    else:
        key = "Close" if "Close" in raw.columns else None
        prices = raw[[key]].rename(columns={key: symbols[0]}) if key else pd.DataFrame()
    if isinstance(prices, pd.Series):
        prices = prices.to_frame(name=symbols[0])
    prices.index = pd.to_datetime(prices.index).tz_localize(None)
    return prices.apply(pd.to_numeric, errors="coerce").sort_index()

def xirr(flows):
    if len(flows) < 2:
        return None
    t0 = flows[0][0]
    def f(rate):
        return sum(v / ((1 + rate) ** ((d - t0).days / 365.25)) for d, v in flows)
    lo, hi = -0.999, 10.0
    try:
        flo, fhi = f(lo), f(hi)
        if flo * fhi > 0:
            return None
        for _ in range(160):
            mid = (lo + hi) / 2
            fm = f(mid)
            if abs(fm) < 1e-8:
                return mid
            if flo * fm <= 0:
                hi = mid
            else:
                lo, flo = mid, fm
        return (lo + hi) / 2
    except (OverflowError, ValueError, ZeroDivisionError):
        return None


def xirr_fast(flows):
    """Newton XIRR for rolling-window batches; bisection fallback for hard cases."""
    if len(flows) < 2:
        return None
    t0 = flows[0][0]
    years = np.array([(d - t0).days / 365.25 for d, _ in flows], dtype=float)
    values = np.array([v for _, v in flows], dtype=float)
    rate = 0.08
    for _ in range(24):
        base = 1.0 + rate
        if base <= 0:
            break
        powers = np.power(base, years)
        npv = np.sum(values / powers)
        derivative = np.sum(-years * values / (powers * base))
        if not math.isfinite(npv) or not math.isfinite(derivative) or abs(derivative) < 1e-12:
            break
        step = npv / derivative
        candidate = rate - step
        if candidate <= -0.999 or candidate > 10 or not math.isfinite(candidate):
            break
        rate = candidate
        if abs(step) < 1e-8:
            return rate
    return xirr(flows)

def execution_date(index, year, month, day):
    mask = (index.year == year) & (index.month == month)
    dates = index[mask]
    if len(dates) == 0:
        return None
    if day == "ULTIMO":
        return dates[-1]
    eligible = dates[dates.day >= int(day)]
    return eligible[0] if len(eligible) else None

def run_one(series, day, months):
    p = series.dropna()
    if len(p) < MIN_OBS:
        return None
    end = p.index[-1]
    # Use the same complete contribution months for every purchase-day rule.
    # If the latest data month ends before the 25th, close the PAC window in the
    # previous month so that day 25 is not penalised by a missing final purchase.
    last_period = end.to_period("M") - (1 if end.day < 25 else 0)
    first_period = last_period - months + 1
    start = first_period.start_time
    window = p.loc[(p.index >= start) & (p.index <= end)]
    if len(window) < min(MIN_OBS, months * 15):
        return None
    flows = []
    shares = 0.0
    executions = []
    month_starts = pd.period_range(start=first_period, end=last_period, freq="M")
    for period in month_starts:
        dt = execution_date(window.index, period.year, period.month, day)
        if dt is None or dt < start or dt > end:
            continue
        price = float(window.loc[dt])
        if not math.isfinite(price) or price <= 0:
            continue
        shares += MONTHLY_EUR / price
        flows.append((dt, -MONTHLY_EUR))
        executions.append(dt)
    # Reject incomplete windows instead of comparing different contribution counts.
    if len(executions) != months:
        return None
    final_price = float(window.iloc[-1])
    final_value = shares * final_price
    invested = len(executions) * MONTHLY_EUR
    flows.append((window.index[-1], final_value))
    irr = xirr(flows)
    # Unitised NAV removes the effect of contributions: it follows the ETF price.
    nav = window / float(window.iloc[0])
    dd = nav / nav.cummax() - 1
    return {
        "months": months, "day": day, "installments": len(executions),
        "invested_eur": round(invested, 2), "final_value_eur": round(final_value, 2),
        "profit_eur": round(final_value - invested, 2),
        "xirr": round(irr, 6) if irr is not None and math.isfinite(irr) else None,
        "max_drawdown": round(float(dd.min()), 6),
        "first_buy": executions[0].strftime("%Y-%m-%d"),
        "last_buy": executions[-1].strftime("%Y-%m-%d"),
        "end_date": window.index[-1].strftime("%Y-%m-%d")
    }


def rolling_window_one(series, end_period, month_map, months=36):
    """One complete rolling PAC window ending in end_period, valued at that month's last close."""
    p = series.dropna()
    month_dates = month_map.get(end_period)
    if month_dates is None or len(month_dates) == 0:
        return None
    valuation_date = month_dates[-1]
    first_period = end_period - months + 1
    window = p.loc[(p.index >= first_period.start_time) & (p.index <= valuation_date)]
    if len(window) < months * 15:
        return None
    day_results = []
    for day in DAYS:
        shares = 0.0
        flows = []
        executions = []
        for period in pd.period_range(first_period, end_period, freq="M"):
            dates = month_map.get(period, [])
            if dates is None or len(dates) == 0:
                break
            if day == "ULTIMO":
                dt = dates[-1]
            else:
                eligible = [d for d in dates if d.day >= int(day)]
                if not eligible:
                    break
                dt = eligible[0]
            price = float(p.loc[dt])
            if not math.isfinite(price) or price <= 0:
                break
            shares += MONTHLY_EUR / price
            flows.append((dt, -MONTHLY_EUR))
            executions.append(dt)
        if len(executions) != months:
            continue
        final_value = shares * float(window.loc[valuation_date])
        flows.append((valuation_date, final_value))
        irr = xirr_fast(flows)
        if irr is None or not math.isfinite(irr):
            continue
        day_results.append({
            "day": day, "xirr": round(irr, 6),
            "final_value_eur": round(final_value, 2),
            "invested_eur": round(months * MONTHLY_EUR, 2),
            "profit_eur": round(final_value - months * MONTHLY_EUR, 2),
            "first_buy": executions[0].strftime("%Y-%m-%d"),
            "last_buy": executions[-1].strftime("%Y-%m-%d")
        })
    if len(day_results) != len(DAYS):
        return None
    best = max(day_results, key=lambda x: x["xirr"])
    return {
        "window_start": first_period.start_time.strftime("%Y-%m"),
        "window_end": str(end_period),
        "valuation_date": valuation_date.strftime("%Y-%m-%d"),
        "installments": months,
        "best_day": best["day"],
        "best_xirr": best["xirr"],
        "day_results": day_results
    }


def rolling_analysis(records, months=36):
    """Monthly rolling windows; each ETF-window pair is one observation in descriptive aggregates."""
    out = []
    for rec in records:
        # Use the ETF's own available monthly closes; incomplete windows are skipped.
        series = rec.pop("_series", None)
        if series is None or series.empty:
            continue
        clean = series.dropna()
        grouped = clean.groupby(clean.index.to_period("M"))
        month_map = {period: group.index for period, group in grouped}
        available = sorted(month_map)
        windows = []
        for end_period in available:
            if end_period - months + 1 < available[0]:
                continue
            result = rolling_window_one(clean, end_period, month_map, months)
            if result:
                windows.append(result)
        if windows:
            out.append({
                "ticker": rec["ticker"], "name": rec["name"],
                "geography": rec["geography"], "windows": windows
            })
    day_values = {str(d): [] for d in DAYS}
    wins = {str(d): 0 for d in DAYS}
    comparisons = []
    total_windows = 0
    for rec in out:
        for w in rec["windows"]:
            total_windows += 1
            wins[str(w["best_day"])] += 1
            vals = {str(x["day"]): x["xirr"] for x in w["day_results"]}
            for d, v in vals.items():
                day_values[d].append(v)
            comparisons.append(vals)
    aggregate = {}
    for d in DAYS:
        vals = sorted(day_values[str(d)])
        n = len(vals)
        aggregate[str(d)] = {
            "mean_xirr": round(sum(vals) / n, 6) if n else None,
            "median_xirr": round(vals[n // 2], 6) if n else None,
            "best_windows": wins[str(d)],
            "best_window_share": round(wins[str(d)] / total_windows, 4) if total_windows else None,
            "observations": n
        }
    # Paired comparisons on identical ETF-window observations.
    for day, label, share_key in [
        ("5", "comparison_5_vs_15", "day5_outperformed_share"),
        ("25", "comparison_25_vs_15", "day25_outperformed_share"),
        ("ULTIMO", "comparison_last_vs_15", "last_outperformed_share")
    ]:
        deltas = [row[day] - row["15"] for row in comparisons if day in row and "15" in row]
        aggregate[label] = {
            "mean_xirr_difference": round(sum(deltas) / len(deltas), 6) if deltas else None,
            share_key: round(sum(x > 0 for x in deltas) / len(deltas), 4) if deltas else None,
            "paired_windows": len(deltas)
        }
    return {
        "months": months, "method": "Finestre mensili mobili sovrapposte; rata 300 EUR; sette giorni di acquisto; 36 versamenti per ogni finestra; XIRR sui flussi effettivi fino alla liquidazione all'ultimo close del mese.",
        "etfs": len(out), "windows": total_windows,
        "aggregate": aggregate, "records": out
    }

def main():
    uni = pd.read_csv(UNIVERSE, dtype=str).fillna("")
    # Only single-country and regional exposures. Exclude global, thematic/index,
    # leveraged/ETP and factor instruments from this dedicated geographic PAC.
    allowed = {"paese", "regione", "paese coperto"}
    uni["class_norm"] = uni["classification"].str.strip().str.lower()
    uni = uni[uni["class_norm"].isin(allowed)].copy()
    uni = uni[~uni["ticker"].str.upper().str.contains("WNAS|WRTY|WS5X|WSPX|WSPE|WMIB", regex=True)]
    uni["symbol"] = uni["ticker"].map(symbol_for)
    prices = download(uni["symbol"].tolist())
    records, failures = [], []
    rolling_sources = []
    for _, row in uni.iterrows():
        symbol = row["symbol"]
        if symbol not in prices.columns:
            failures.append({"ticker": row["ticker"], "name": row["name"], "geography": row["geography"],
                             "status": "PREZZI NON DISPONIBILI", "symbol": symbol})
            continue
        series = prices[symbol].dropna()
        if len(series) < MIN_OBS:
            failures.append({"ticker": row["ticker"], "name": row["name"], "geography": row["geography"],
                             "status": "STORICO INSUFFICIENTE", "observations": int(len(series)), "symbol": symbol})
            continue
        results = []
        for horizon in HORIZONS:
            for day in DAYS:
                result = run_one(series, day, horizon)
                if result:
                    results.append(result)
        if results:
            records.append({
                "ticker": row["ticker"], "symbol": symbol, "name": row["name"],
                "geography": row["geography"], "classification": row["classification"],
                "first_price": series.index[0].strftime("%Y-%m-%d"),
                "last_price": series.index[-1].strftime("%Y-%m-%d"),
                "observations": int(len(series)), "results": results
            })
            rolling_sources.append({
                "ticker": row["ticker"], "name": row["name"],
                "geography": row["geography"], "_series": series
            })
        else:
            failures.append({"ticker": row["ticker"], "name": row["name"], "geography": row["geography"],
                             "status": "NESSUNA FINESTRA VALIDA", "observations": int(len(series)), "symbol": symbol})
    rolling = rolling_analysis(rolling_sources, 36)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "method": {"monthly_contribution_eur": MONTHLY_EUR, "days": DAYS, "horizons_months": HORIZONS,
                   "execution": "Prima seduta disponibile dal giorno indicato; ULTIMO = ultima seduta del mese",
                   "universe": "INDEX geografico: Paese e Regione; esclusi Global, indici/tematici, factor ed ETP",
                   "xirr": "XIRR money-weighted con versamenti alle date effettive e liquidazione teorica all'ultimo close",
                   "drawdown": "Drawdown del NAV unitizzato del sottostante, non della somma nominale dei versamenti",
                   "limitations": ["Risultati teorici: non includono commissioni, spread, imposte o interessi sulla liquidità.",
                                   "Storico dipendente dal listing e dal provider prezzi; finestre non disponibili sono escluse.",
                                   "Universo corrente: possibile survivorship bias; non equivale a un universo storico point-in-time."]},
        "summary": {"universe_candidates": int(len(uni)), "calculated": len(records), "excluded": len(failures),
                    "price_start": min((r["first_price"] for r in records), default=None),
                    "price_end": max((r["last_price"] for r in records), default=None)},
        "records": records, "excluded": failures, "rolling_36m": rolling
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload["summary"], ensure_ascii=False))

if __name__ == "__main__":
    main()
