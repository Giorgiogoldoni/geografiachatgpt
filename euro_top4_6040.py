"""European UCITS 60/40 monthly research backtest.

Builds a continuous monthly series from the first date at which every sleeve has
at least one ETF with a full 12-month signal history. If no ETF in a sleeve has
positive momentum, it holds the highest risk-adjusted candidate in that sleeve
(rather than dropping the month). No prices or returns are fabricated.
"""
import json, warnings
from datetime import datetime, timezone
from pathlib import Path
import pandas as pd
import yfinance as yf
from world_top4 import stats, metrics

OUT=Path("euro_top4_6040.json")
START="2010-01-01"
REGIONS={
 "Developed": ["CSCA.MI","IAEX.AS","IBCJ.DE"],
 "Asia-Pacific": ["SJPA.MI","FLXK.MI","FLXI.MI"],
 "Latin America": ["D5BI.DE","FLXB.MI","LTAM.MI","ALAT.MI"],
 "Africa-Middle East": ["SRSA.MI","IQQ5.DE"],
}
DEFENSIVE={"Cash-like EUR":("XEON.DE",0.24),"Gold ETC":("SGLD.MI",0.16)}
BENCH="VWCE.DE"
CASH_BENCH="XEON.DE"
ETF_META={
 "CSCA.MI":{"isin":"IE00B52SF786","exchange":"Borsa Italiana","currency":"EUR"},"IAEX.AS":{"isin":"IE00B0M62Y33","exchange":"Euronext Amsterdam","currency":"EUR"},"IBCJ.DE":{"isin":"IE00B4M7GH52","exchange":"Xetra","currency":"EUR"},
 "SJPA.MI":{"isin":"IE00B4L5YX21","exchange":"Borsa Italiana","currency":"EUR"},"FLXK.MI":{"isin":"IE00BHZRR030","exchange":"Borsa Italiana","currency":"EUR"},"FLXI.MI":{"isin":"IE00BHZRQZ17","exchange":"Borsa Italiana","currency":"EUR"},
 "D5BI.DE":{"isin":"LU0476289466","exchange":"Xetra","currency":"EUR"},"FLXB.MI":{"isin":"IE00BHZRQY00","exchange":"Borsa Italiana","currency":"EUR"},"LTAM.MI":{"isin":"IE00B27YCK28","exchange":"Borsa Italiana","currency":"EUR"},"ALAT.MI":{"isin":"LU1681045024","exchange":"Borsa Italiana","currency":"EUR"},
 "SRSA.MI":{"isin":"IE00B52XQP83","exchange":"Borsa Italiana","currency":"EUR"},"IQQ5.DE":{"isin":"IE00B1FZS574","exchange":"Xetra","currency":"EUR"},
 "XEON.DE":{"isin":"LU0290358497","exchange":"Xetra","currency":"EUR"},"SGLD.MI":{"isin":"IE00B4ND3602","exchange":"Borsa Italiana","currency":"EUR","instrument_type":"ETC"},"VWCE.DE":{"isin":"IE00BK5BQT80","exchange":"Xetra","currency":"EUR"}
}
def instrument(ticker):
 return {"ticker":ticker,**ETF_META.get(ticker,{"isin":None,"exchange":None,"currency":"EUR"})}

def download(symbols):
 raw=yf.download(sorted(set(symbols)),start=START,auto_adjust=True,progress=False,threads=False,group_by="column")
 if raw is None or raw.empty: raise RuntimeError("Nessun prezzo restituito da Yahoo Finance")
 close=raw["Close"] if isinstance(raw.columns,pd.MultiIndex) else raw[["Close"]].rename(columns={"Close":symbols[0]})
 if isinstance(close,pd.Series): close=close.to_frame(name=symbols[0])
 close.index=pd.to_datetime(close.index).tz_localize(None)
 return close.apply(pd.to_numeric,errors="coerce").sort_index().dropna(how="all")

def candidate_list(prices, assets, signal_date, start_month, end_month):
 ranked=[]
 for ticker in assets:
  if ticker not in prices: continue
  z=stats(prices[ticker],signal_date)
  if not z or z.get("momentum_12m") is None: continue
  a=start_month.get(ticker); b=end_month.get(ticker)
  if pd.isna(a) or pd.isna(b) or a<=0: continue
  vol=z.get("vol_annual")
  if not vol or vol<=0: continue
  ranked.append({"ticker":ticker,**z,"score":z["return_68d"]/(vol**2)})
 positive=[x for x in ranked if x["return_68d"]>0 and x["momentum_12m"]>0]
 pool=positive if positive else ranked
 return sorted(pool,key=lambda x:x["score"],reverse=True), bool(positive)

def contiguous(rows):
 dates=[pd.Period(x["holding_to"],freq="M") for x in rows]
 return all((dates[i]-dates[i-1]).n==1 for i in range(1,len(dates)))

def build_current_composition(prices):
 latest=prices.dropna(how="all").index.max()
 monthly=prices.resample("ME").last().dropna(how="all")
 if latest is not None and latest.to_period("M")==pd.Timestamp.now(tz="UTC").to_period("M"):
  monthly=monthly.iloc[:-1]
 if monthly.empty:
  return {"status":"NON DISPONIBILE","holdings":[],"weights":{}}
 signal_date=monthly.index[-1]
 signal_prices=monthly.loc[signal_date]
 picks=[]; fallback_areas=[]; weights={}; holdings=[]

 def add_holding(ticker,weight,sleeve,role,score=None,momentum_12m=None):
  weights[ticker]=weights.get(ticker,0.0)+weight
  existing=next((x for x in holdings if x["ticker"]==ticker),None)
  if existing:
   existing["weight"]+=weight
   if sleeve not in existing["sleeves"]: existing["sleeves"].append(sleeve)
  else:
   holdings.append({"ticker":ticker,"weight":weight,"role":role,"sleeves":[sleeve],
                    "score":score,"momentum_12m":momentum_12m})

 for area,assets in REGIONS.items():
  ranked,has_positive=candidate_list(prices,assets,signal_date,signal_prices,signal_prices)
  if ranked and has_positive:
   chosen=ranked[0]
   picks.append({"area":area,"ticker":chosen["ticker"],"score":chosen["score"],
                 "momentum_12m":chosen.get("momentum_12m"),"weight":0.15,"cash_fallback":False})
   add_holding(chosen["ticker"],0.15,area,"AZIONARIO",chosen["score"],chosen.get("momentum_12m"))
  else:
   fallback_areas.append(area)
   picks.append({"area":area,"ticker":"XEON.DE","score":None,"momentum_12m":None,
                 "weight":0.15,"cash_fallback":True})
   add_holding("XEON.DE",0.15,area+" · fallback liquidità","LIQUIDITÀ")
 for label,(ticker,weight) in DEFENSIVE.items():
  px=signal_prices.get(ticker)
  if pd.isna(px) or px<=0:
   return {"status":"COMPOSIZIONE PARZIALE — DIFENSIVO NON DISPONIBILE",
           "signal_date":signal_date.strftime("%Y-%m-%d"),"holdings":holdings,"weights":weights}
  add_holding(ticker,weight,label,"DIFENSIVO")
 picks=[{**p,**instrument(p["ticker"])} for p in picks]
 holdings=[{**h,**instrument(h["ticker"])} for h in holdings]
 total=sum(weights.values())
 complete=len(picks)==4 and abs(total-1.0)<1e-8
 return {"status":"COMPOSIZIONE COMPLETA" if complete else "COMPOSIZIONE PARZIALE — NON OPERATIVA",
         "signal_date":signal_date.strftime("%Y-%m-%d"),
         "effective_from":(signal_date+pd.offsets.MonthBegin(1)).strftime("%Y-%m-%d"),
         "effective_to":(signal_date+pd.offsets.MonthEnd(1)).strftime("%Y-%m-%d"),
         "latest_price_date":latest.strftime("%Y-%m-%d"),
         "equity_target_weight":0.60,"defensive_base_weight":0.40,
         "picks":picks,"fallback_areas":fallback_areas,"holdings":holdings,
         "weights":{k:float(v) for k,v in weights.items()},"total_weight":float(total),
         "note":"Segnale fissato all'ultima chiusura mensile completa. 15% per ciascuna delle quattro aree; 24% XEON e 16% SGLD, con eventuali sleeve azionarie senza momentum positivo trasferite a XEON. SGLD è un ETC, non un ETF UCITS."}


def main():
 symbols=sum(REGIONS.values(),[])+[x[0] for x in DEFENSIVE.values()]+[BENCH,CASH_BENCH]
 prices=download(symbols); latest=prices.dropna(how="all").index[-1]
 monthly=prices.resample("ME").last().dropna(how="all")
 # Never treat the current, unfinished month as a completed holding period.
 if latest.to_period("M")==pd.Timestamp.now(tz="UTC").to_period("M"): monthly=monthly.iloc[:-1]
 dates=list(monthly.index); rows=[]; skipped=[]
 for i in range(1,len(dates)):
  signal_date=dates[i-1]; end_date=dates[i]
  start_prices=monthly.loc[signal_date]; end_prices=monthly.loc[end_date]
  picks=[]; weights={}; fallback_areas=[]
  for area,assets in REGIONS.items():
   ranked,has_positive=candidate_list(prices,assets,signal_date,start_prices,end_prices)
   if not ranked or not has_positive:
    # A sleeve with no positive 68-session + 12-month momentum goes to EUR cash.
    fallback_areas.append(area)
    picks.append({"area":area,"ticker":"XEON.DE","score":None,"return_68d":None,
     "vol_annual":None,"momentum_12m":None,"positive_momentum_pool":False,"cash_fallback":True})
    weights["XEON.DE"]=weights.get("XEON.DE",0)+0.15
   else:
    chosen=ranked[0]
    picks.append({"area":area,**chosen,"positive_momentum_pool":True,"cash_fallback":False})
    weights[chosen["ticker"]]=weights.get(chosen["ticker"],0)+0.15
  defensive_ok=True
  for _,(ticker,w) in DEFENSIVE.items():
   a=start_prices.get(ticker); b=end_prices.get(ticker)
   if pd.isna(a) or pd.isna(b) or a<=0:
    defensive_ok=False; break
   weights[ticker]=weights.get(ticker,0)+w
  if not defensive_ok:
   skipped.append({"signal_date":signal_date.strftime("%Y-%m-%d"),"reason":"Missing defensive sleeve price"})
   continue
  ret=sum(w*(float(end_prices[t]/start_prices[t])-1) for t,w in weights.items())
  ba=start_prices.get(BENCH); bb=end_prices.get(BENCH)
  bench_ret=float(bb/ba-1) if pd.notna(ba) and pd.notna(bb) and ba>0 else None
  xa=start_prices.get(CASH_BENCH); xb=end_prices.get(CASH_BENCH)
  xeon_ret=float(xb/xa-1) if pd.notna(xa) and pd.notna(xb) and xa>0 else None
  picks=[{**p,**instrument(p["ticker"])} for p in picks]
  rows.append({"signal_date":signal_date.strftime("%Y-%m-%d"),"holding_to":end_date.strftime("%Y-%m-%d"),
   "return":float(ret),"benchmark_return":bench_ret,"xeon_return":xeon_ret,"picks":picks,
   "defensive":[{**instrument(t),"weight":w} for t,w in weights.items() if t not in [x["ticker"] for x in picks]],
   "weights":weights,"fallback_areas":fallback_areas})
 # Metrics are meaningful only on a contiguous monthly return stream.
 is_contiguous=contiguous(rows)
 if rows and not is_contiguous:
  raise RuntimeError("Il controllo qualità ha rilevato mesi mancanti nella serie EURO; metriche non pubblicate")
 benchmark_rows=[{"holding_to":x["holding_to"],"return":x["benchmark_return"]} for x in rows if x["benchmark_return"] is not None]
 benchmark_contiguous=contiguous(benchmark_rows)
 current_composition=build_current_composition(prices)
 result={"generated_at":datetime.now(timezone.utc).isoformat(),"latest_price_date":latest.strftime("%Y-%m-%d"),
  "data_source":"Yahoo Finance adjusted daily prices; European listing symbols; not official issuer NAV data",
  "methodology":{"equity_weight":0.60,"defensive_weight":0.40,"regional_equity_weights":"15% per each of four sleeves",
   "defensive_split":"24% XEON.DE EUR overnight-rate proxy + 16% SGLD.MI gold ETC",
   "ranking":"68-session return / annualized volatility squared; invest in a regional ETF only when both 68-session and 12-month momentum are positive; otherwise redirect that 15% sleeve to XEON.DE; monthly rebalance",
   "fallback_policy":"Dynamic equity exposure: each region without a positive-momentum candidate moves its 15% sleeve to XEON.DE; total cash-like allocation can therefore exceed 24% and total equity exposure can fall below 60%.",
   "signal_rule":"Signal at prior month-end close; hold selected assets over the following calendar month",
   "warning":"Independent European UCITS approximation, not official Logical Invest. Universe limited to mapped candidates with uneven coverage. XEON is cash-like; SGLD is an ETC, not a UCITS ETF. No fees, taxes, slippage, FX hedging. ETF prices are European EUR listings; VWCE.DE is equity benchmark and XEON.DE cash benchmark."},
  "regions":REGIONS,"defensive":DEFENSIVE,"current_composition":current_composition,"metrics":metrics(rows),
  "benchmark_aligned_portfolio_metrics":metrics([x for x in rows if x["benchmark_return"] is not None]),
  "benchmark_metrics":metrics(benchmark_rows),"benchmark":BENCH,
  "xeon_metrics":metrics([{"holding_to":x["holding_to"],"return":x["xeon_return"]} for x in rows if x["xeon_return"] is not None]),"cash_benchmark":CASH_BENCH,
  "selection_months":len(rows),"history":rows[-120:],"history_fields":["signal_date","holding_to","ticker","isin","exchange","currency","weight","return","benchmark_return","xeon_return"],
  "selection_frequency":{},"quality":{"continuous_months":is_contiguous,"benchmark_continuous_months":benchmark_contiguous,
   "first_month":rows[0]["holding_to"] if rows else None,"last_month":rows[-1]["holding_to"] if rows else None,
   "skipped_months":skipped,"cash_fallback_months":sum(bool(x["fallback_areas"]) for x in rows),
   "cash_fallback_area_frequency":{area:sum(area in x["fallback_areas"] for x in rows) for area in REGIONS}},
  "selection_frequency":{}}
 counts={}
 for row in rows:
  for pick in row["picks"]: counts[pick["ticker"]]=counts.get(pick["ticker"],0)+1
 result["selection_frequency"]=dict(sorted(counts.items(),key=lambda x:(-x[1],x[0])))
 OUT.write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False),encoding="utf-8")
 print("EURO 60/40",latest.date(),"months",len(rows),"continuous",is_contiguous,
       "first",result["quality"]["first_month"],"last",result["quality"]["last_month"],
       "skipped",len(skipped),"fallback",result["quality"]["cash_fallback_months"])
if __name__=="__main__":
 warnings.filterwarnings("ignore"); main()
