"""Honest proxy backtest for Theta Lockstep (no free option chain exists).

Spreads are Black-Scholes marked daily: enter a 5-session put credit
spread (short 3% OTM, long a further 2.5% out) at implied vol =
realized vol20 x IV_MULT, hold to expiry, pay a per-leg spread cost on
entry and half on exit. The daily bank/stop lock needs
intraday paths and is NOT in these numbers; it only truncates tails.
IV_MULT=1.0 is the no-variance-risk-premium null: the edge, if any, is
exactly the gap between implied and realized vol, so it is shown, not
assumed away. Signal at close t trades t -> t+1; no lookahead.
"""
from __future__ import annotations

import json
import math
import subprocess
import sys

from strategy import (SHORT_OTM, SPREAD_UNDERLYINGS, WIDTH, mppm10,
                      trend_signal)

HOLD = 5
COST_LEG = 0.04          # $/share per leg crossed (SPY/QQQ spreads ~2-5c)


def fetch_closes(symbol: str, years: int = 3) -> list[float]:
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?range={years}y&interval=1d")
    out = subprocess.run(["curl", "-s", "-m", "25", "-A", "Mozilla/5.0", url],
                         capture_output=True, text=True, check=True).stdout
    closes = json.loads(out)["chart"]["result"][0]["indicators"]["quote"][0]["close"]
    return [c for c in closes if c]


def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_put(spot: float, strike: float, years: float, vol: float) -> float:
    if years <= 0:
        return max(strike - spot, 0.0)
    d1 = (math.log(spot / strike) + 0.5 * vol * vol * years) / (vol * math.sqrt(years))
    d2 = d1 - vol * math.sqrt(years)
    return strike * _ncdf(-d2) - spot * _ncdf(-d1)


def run(series: dict[str, list[float]], iv_mult: float = 1.15,
        risk_frac: float = 0.054, cost_leg: float = COST_LEG) -> list[float]:
    n = min(len(v) for v in series.values())
    series = {k: v[-n:] for k, v in series.items()}
    daily: list[float] = []
    t = 60
    while t + HOLD < n:
        signals = {s: sig for s in SPREAD_UNDERLYINGS
                   if (sig := trend_signal(s, series[s][:t + 1]))}
        legs = []
        for sym in SPREAD_UNDERLYINGS:
            s = signals[sym]
            ks, kl = s.price * (1 - SHORT_OTM), s.price * (1 - SHORT_OTM - WIDTH)
            vol = s.vol20 * math.sqrt(252) * iv_mult
            credit = bs_put(s.price, ks, HOLD / 252, vol) - bs_put(s.price, kl, HOLD / 252, vol)
            max_loss = (ks - kl) - credit
            units = (risk_frac / len(SPREAD_UNDERLYINGS)) / (max_loss / s.price)
            legs.append((sym, s.price, vol, ks, kl, credit, units))
        prev = sum(u * c / s0 for _, s0, _, _, _, c, u in legs)
        entry_cost = sum(u * 2 * cost_leg / s0 for _, s0, _, _, _, _, u in legs)
        for d in range(1, HOLD + 1):
            years = max(HOLD - d, 0) / 252
            val = sum(u * (bs_put(series[sym][t + d], ks, years, vol)
                           - bs_put(series[sym][t + d], kl, years, vol)) / s0
                      for sym, s0, vol, ks, kl, _, u in legs)
            pnl = prev - val
            if d == 1:
                pnl -= entry_cost
            if d == HOLD:
                pnl -= entry_cost * 0.5
            daily.append(pnl)
            prev = val
        t += HOLD
    return daily


def report(name: str, daily: list[float]) -> None:
    thirds = [daily[i * len(daily) // 3:(i + 1) * len(daily) // 3] for i in range(3)]
    races = [daily[i:i + 5] for i in range(0, len(daily) - 4, 5)]
    race_mppm = sorted(mppm10(r) for r in races)
    print(f"{name}: mu={sum(daily)/len(daily)*1e4:+.1f}bp/day MPPM10={mppm10(daily):+.3f} "
          f"worst_day={min(daily)*100:+.2f}%")
    print("  thirds bp/day:", "/".join(f"{sum(x)/len(x)*1e4:+.1f}" for x in thirds),
          "| race median MPPM10:", f"{race_mppm[len(race_mppm)//2]:+.2f}",
          f"| races>0: {sum(1 for m in race_mppm if m > 0)/len(races):.0%}")


if __name__ == "__main__":
    names = list(SPREAD_UNDERLYINGS)
    data = {s: fetch_closes(s) for s in names}
    for s in names:
        print(s, len(data[s]), "last", round(data[s][-1], 2))
    report("IV=RV (null)               ", run(data, iv_mult=1.0))
    report("IV=1.15xRV                 ", run(data, iv_mult=1.15))
    report("IV=1.30xRV                 ", run(data, iv_mult=1.30))
    report("IV=1.15, 2x leg cost       ", run(data, iv_mult=1.15, cost_leg=0.08))
    report("IV=1.15, risk 2%           ", run(data, iv_mult=1.15, risk_frac=0.02))
    report("IV=1.15, risk 8%           ", run(data, iv_mult=1.15, risk_frac=0.08))
    sys.exit(0)
