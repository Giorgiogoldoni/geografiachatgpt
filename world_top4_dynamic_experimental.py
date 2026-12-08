"""Dynamic equity/defensive allocation experiment for World Top 4.

Research-only. Leaves all existing baseline and solver outputs untouched.
Uses 68 daily observations, monthly signals, four provisional regional winners,
and a separate defensive bond sleeve selected from GSY/VTIP/TIP/TLT/SHY/IEF.

Risk-budget variants:
- fixed_40 / fixed_50 / fixed_60: constant equity share
- dynamic_trend: 60% equity only when ACWI is above its 200-day average AND
  its 68-day return is positive; otherwise 40%.

Equity winners receive 10%-40% relative weights from a 5%-grid modified-Sharpe
optimizer. The top two defensive ETFs are selected by the same 68-day score
and held equally. The dynamic rule is a testable proxy, not LI's disclosed rule.
"""
import json
import warnings
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

import world_top4_6040 as base

LB = 68
OUT = Path("world_top4_dynamic_experimental.json")
DEFENSIVE = ["GSY", "VTIP", "TIP", "TLT", "SHY", "IEF"]
GRID_UNITS = range(2, 9)  # 10%-40% per equity ETF, in 5% steps
VARIANTS = {
    "fixed_40": 0.40,
    "fixed_50": 0.50,
    "fixed_60": 0.60,
    "dynamic_trend": None,
}
LI_SNAPSHOTS = {
    "2025-12": {"EPI": 0.20, "EWP": 0.20, "GLD": 0.20, "TLT": 0.30},
    "2026-01": {"EWM": 0.24, "EWO": 0.36, "GLD": 0.16, "GSY": 0.24},
    "2026-02": {"EWP": 0.30, "GLD": 0.16, "GSY": 0.24, "GXG": 0.06, "VPL": 0.24},
    "2026-03": {"EWP": 0.30, "GLD": 0.16, "GSY": 0.24, "UAE": 0.06, "VPL": 0.24},
    "2026-04": {"ASHR": 0.16, "GLD": 0.24, "GSY": 0.36, "NORW": 0.24},
    "2026-05": {"ASHR": 0.24, "GSY": 0.16, "NORW": 0.36, "VTIP": 0.24},
    "2026-06": {"EPU": 0.04, "EWO": 0.20, "EWT": 0.16, "GSY": 0.24, "VTIP": 0.36},
    "2026-07": {"EWO": 0.28, "EWS": 0.04, "GREK": 0.08, "GSY": 0.60},
    "2026-08": {"EWS": 0.08, "GREK": 0.04, "GSY": 0.60, "NORW": 0.28},
    "2026-09": {"AFK": 0.08, "COLO": 0.08, "NORW": 0.16, "GSY": 0.60},
    "2026-10": {"EWS": 0.16, "EWZ": 0.08, "GSY": 0.60, "QQQ": 0.16},
    "2026-11": {"EPI": 0.16, "EPOL": 0.16, "GSY": 0.60, "UAE": 0.08},
}
LI_REPORTED_RETURNS = {"2025-12": 0.013, "2026-01": 0.058, "2026-02": 0.04, "2026-03": -0.065, "2026-04": 0.013, "2026-05": 0.001, "2026-06": 0.018, "2026-07": 0.011, "2026-08": 0.026, "2026-09": -0.017, "2026-10": -0.03, "2026-11": 0.026, "2026-12": 0.003}


def daily_returns(prices, ticker, signal_date):
    if ticker not in prices.columns:
        return None
    s = prices.loc[:signal_date, ticker].dropna()
    if len(s) < LB + 1:
        return None
    r = s.pct_change().dropna().tail(LB)
    if len(r) != LB or not np.isfinite(r.to_numpy()).all():
        return None
    return r


def score(r):
    if r is None or len(r) != LB:
        return None
    vol = float(r.std(ddof=1))
    if not np.isfinite(vol) or vol <= 0:
        return None
    return float(r.mean() / (vol ** 2))


def rank_assets(prices, tickers, signal_date):
    ranked = []
    for ticker in tickers:
        r = daily_returns(prices, ticker, signal_date)
        s = score(r)
        if s is not None:
            ranked.append({
                "ticker": ticker,
                "score": s,
                "return_68d": float((1 + r).prod() - 1),
                "volatility_68d": float(r.std(ddof=1)),
            })
    return sorted(ranked, key=lambda x: x["score"], reverse=True)


def optimize_weights(prices, tickers, signal_date, min_units=2, max_units=8):
    series = [daily_returns(prices, t, signal_date) for t in tickers]
    if any(x is None for x in series):
        return None
    frame = pd.concat(series, axis=1).dropna()
    frame.columns = tickers
    if len(frame) < 50:
        return None
    best_score, best = -np.inf, None
    n = len(tickers)
    # Four equity sleeves only: enumerate a small 5%-grid, constrained 10%-40%.
    if n == 4:
        import itertools
        candidates = itertools.product(GRID_UNITS, repeat=n)
    elif n == 2:
        candidates = ((i, 20 - i) for i in range(0, 21))
    else:
        return None
    for units in candidates:
        if sum(units) != 20:
            continue
        w = np.asarray(units, dtype=float) / 20.0
        port = frame.to_numpy() @ w
        vol = float(np.std(port, ddof=1))
        if vol <= 0 or not np.isfinite(vol):
            continue
        value = float(np.mean(port) / (vol ** 2))
        if value > best_score:
            best_score, best = value, w
    if best is None:
        return None
    return {t: float(w) for t, w in zip(tickers, best)}, float(best_score)


def risk_regime(prices, signal_date):
    if base.BENCH not in prices.columns:
        return {"equity_weight": 0.50, "state": "NEUTRAL_DATA_MISSING"}
    s = prices.loc[:signal_date, base.BENCH].dropna()
    if len(s) < 201:
        return {"equity_weight": 0.50, "state": "NEUTRAL_INSUFFICIENT_HISTORY"}
    ret68 = float(s.iloc[-1] / s.iloc[-LB-1] - 1)
    sma200 = float(s.tail(200).mean())
    above = bool(s.iloc[-1] > sma200)
    risk_on = above and ret68 > 0
    return {
        "equity_weight": 0.60 if risk_on else 0.40,
        "state": "RISK_ON" if risk_on else "RISK_OFF",
        "acwi_return_68d": ret68,
        "acwi_above_sma200": above,
        "acwi_sma200": sma200,
    }


def monthly_decisions(prices):
    monthly = prices.resample("ME").last().dropna(how="all")
    latest = prices.dropna(how="all").index[-1]
    if latest.to_period("M") == pd.Timestamp.now(tz="UTC").to_period("M"):
        monthly = monthly.iloc[:-1]
    decisions = []
    for i in range(1, len(monthly.index)):
        signal = monthly.index[i - 1]
        picks = {}
        for region, universe in base.REGIONS.items():
            ranked = rank_assets(prices, universe, signal)
            if not ranked:
                picks = {}
                break
            picks[region] = ranked[0]
        if len(picks) != 4 or len({x["ticker"] for x in picks.values()}) != 4:
            continue
        equity_tickers = [x["ticker"] for x in picks.values()]
        equity_result = optimize_weights(prices, equity_tickers, signal, 2, 8)
        defensive_rank = rank_assets(prices, DEFENSIVE, signal)
        if not equity_result or len(defensive_rank) < 2:
            continue
        defensive_tickers = [x["ticker"] for x in defensive_rank[:2]]
        defensive_result = optimize_weights(prices, defensive_tickers, signal)
        if not defensive_result:
            continue
        regime = risk_regime(prices, signal)
        decisions.append({
            "signal_date": signal,
            "holding_from": signal,
            "holding_to": monthly.index[i],
            "picks": picks,
            "equity_relative_weights": equity_result[0],
            "equity_solver_score": equity_result[1],
            "defensive_picks": defensive_rank[:2],
            "defensive_relative_weights": defensive_result[0],
            "defensive_solver_score": defensive_result[1],
            "risk_regime": regime,
        })
    return monthly, decisions


def make_rows(monthly, decisions, variant):
    rows = []
    for d in decisions:
        target = VARIANTS[variant]
        if target is None:
            target = d["risk_regime"]["equity_weight"]
        hedge = 1.0 - target
        weights = {}
        for ticker, rel in d["equity_relative_weights"].items():
            weights[ticker] = weights.get(ticker, 0.0) + target * rel
        for ticker, rel in d["defensive_relative_weights"].items():
            weights[ticker] = weights.get(ticker, 0.0) + hedge * rel
        start, end = d["holding_from"], d["holding_to"]
        a, b = monthly.loc[start], monthly.loc[end]
        if any(t not in monthly.columns or pd.isna(a.get(t)) or pd.isna(b.get(t))
               or a[t] <= 0 or b[t] <= 0 for t in weights):
            continue
        ret_usd = sum(w * (float(b[t] / a[t]) - 1.0) for t, w in weights.items())
        fx0, fx1 = a.get(base.FX), b.get(base.FX)
        if pd.isna(fx0) or pd.isna(fx1) or fx1 <= 0:
            continue
        ret_eur = (1.0 + ret_usd) * float(fx0 / fx1) - 1.0
        rows.append({
            "signal_date": start.strftime("%Y-%m-%d"),
            "holding_from": start.strftime("%Y-%m-%d"),
            "holding_to": end.strftime("%Y-%m-%d"),
            "return": float(ret_eur),
            "equity_weight": float(target),
            "defensive_weight": float(hedge),
            "risk_state": d["risk_regime"]["state"],
            "weights": weights,
            "equity_picks": {k: v["ticker"] for k, v in d["picks"].items()},
            "defensive_picks": [x["ticker"] for x in d["defensive_picks"]],
            "risk_regime": d["risk_regime"],
        })
    return rows


def snapshot_classification(holdings):
    equity = sum(v for t, v in holdings.items() if t not in ("GSY", "VTIP", "GLD"))
    defensive = sum(v for t, v in holdings.items() if t in ("GSY", "VTIP", "GLD"))
    total = sum(holdings.values())
    return {
        "equity_weight": equity,
        "defensive_weight": defensive,
        "unclassified_weight": max(0.0, 1.0 - total),
        "reported_total": total,
    }


def logical_invest_comparison(rows):
    by_month = {pd.Timestamp(x["holding_to"]).strftime("%Y-%m"): x for x in rows}
    out = []
    for month, holdings in LI_SNAPSHOTS.items():
        model = by_month.get(month)
        actual = snapshot_classification(holdings)
        item = {
            "month": month,
            "logical_invest_holdings": holdings,
            "logical_invest_reported_monthly_return": LI_REPORTED_RETURNS.get(month),
            "logical_invest": actual,
        }
        if model:
            common = set(model["weights"]) & set(holdings)
            overlap = sum(min(model["weights"][t], holdings[t]) for t in common)
            item["model"] = {
                "equity_weight": model["equity_weight"],
                "defensive_weight": model["defensive_weight"],
                "risk_state": model["risk_state"],
                "weights": model["weights"],
                "equity_picks": model["equity_picks"],
                "defensive_picks": model["defensive_picks"],
                "common_ticker_weight_overlap": overlap,
                "matching_tickers": sorted(common),
            }
            item["equity_weight_difference_pp"] = (
                model["equity_weight"] - actual["equity_weight"]
            ) * 100
            item["defensive_weight_difference_pp"] = (
                model["defensive_weight"] - actual["defensive_weight"]
            ) * 100
        else:
            item["model"] = None
        out.append(item)
    return out


def compact_metrics(rows):
    m = base.metrics(rows)
    keys = ("months", "total_return", "cagr", "volatility", "sharpe_zero_rf",
            "max_drawdown", "ulcer_index", "monthly_win_rate", "avg_monthly_turnover")
    return {k: m.get(k) for k in keys} if m else {"months": 0}


def main():
    tickers = sorted(set(sum(base.REGIONS.values(), []) + DEFENSIVE +
                         [base.BENCH, base.FX]))
    prices = base.download(tickers)
    latest = prices.dropna(how="all").index[-1]
    monthly, decisions = monthly_decisions(prices)
    variants = {name: make_rows(monthly, decisions, name) for name in VARIANTS}
    common = set.intersection(*[
        {x["holding_to"] for x in rows} for rows in variants.values()
    ]) if variants else set()
    common = sorted(common)
    results = {}
    for name, rows in variants.items():
        aligned = [x for x in rows if x["holding_to"] in common]
        results[name] = {
            "metrics_common_period": compact_metrics(aligned),
            "months_common_period": len(aligned),
            "history_last_36_months": aligned[-36:],
            "logical_invest_snapshot_comparison": logical_invest_comparison(aligned),
        }
    benchmark_rows = []
    benchmark = monthly[base.BENCH].dropna()
    fx = monthly[base.FX].dropna()
    for date in common:
        row = next((x for x in variants["dynamic_trend"] if x["holding_to"] == date), None)
        if row is None:
            continue
        start, end = pd.Timestamp(row["holding_from"]), pd.Timestamp(date)
        if start not in benchmark.index or end not in benchmark.index or start not in fx.index or end not in fx.index:
            continue
        ret = float((benchmark.loc[end] / benchmark.loc[start]) *
                    (fx.loc[start] / fx.loc[end]) - 1.0)
        benchmark_rows.append({"holding_to": date, "return": ret})
    results["benchmark_acwi_eur"] = {
        "metrics_common_period": compact_metrics(benchmark_rows),
        "months_common_period": len(benchmark_rows),
    }
    dynamic_rows = variants["dynamic_trend"]
    regime_counts = {}
    for row in dynamic_rows:
        regime_counts[row["risk_state"]] = regime_counts.get(row["risk_state"], 0) + 1
    data = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "latest_price_date": latest.strftime("%Y-%m-%d"),
        "data_source": "Yahoo Finance adjusted daily prices; portfolio and ACWI returns converted from USD to EUR using EURUSD=X",
        "methodology": {
            "lookback_trading_days": LB,
            "equity_selection": "highest mean daily return / daily standard deviation squared in each provisional region",
            "equity_weighting": "10%-40% per selected equity ETF, 5%-grid portfolio modified-Sharpe optimizer",
            "defensive_universe": DEFENSIVE,
            "defensive_selection": "top two by same 68-day modified score; 5%-grid portfolio optimizer",
            "fixed_variants": "40%, 50%, 60% equity; defensive allocation is the complement",
            "dynamic_rule": "60% equity only if ACWI is above its 200-day SMA and its 68-day return is positive; otherwise 40%; neutral 50% if history unavailable",
            "rebalancing": "monthly; signal at prior month-end close, hold next calendar month",
            "regional_universe_warning": "fourth sleeve and some regional memberships remain provisional; inherited from world_top4_6040.py",
            "logical_invest_snapshots": "User-supplied delayed monthly holdings, January-November 2026; April reported monthly return +1.3%; snapshots are validation observations only and are never inputs to model signals",
            "september_snapshot_warning": "Reported September holdings sum to 92%; remaining 8% is left unclassified, not assumed defensive or equity",
            "risk": "Research experiment only; the dynamic 40/60 trend gate is a transparent hypothesis, not a confirmed Logical Invest rule. No fees, taxes or slippage."
        },
        "common_period": {
            "start": common[0] if common else None,
            "end": common[-1] if common else None,
            "months": len(common),
        },
        "dynamic_regime_counts": regime_counts,
        "logical_invest_snapshots": LI_SNAPSHOTS,
        "variants": results,
    }
    OUT.write_text(json.dumps(data, indent=2, allow_nan=False), encoding="utf-8")
    print("World Top 4 dynamic allocation experiment", latest.date(),
          "common months", len(common), "variants", len(VARIANTS))


if __name__ == "__main__":
    warnings.filterwarnings("ignore")
    main()
