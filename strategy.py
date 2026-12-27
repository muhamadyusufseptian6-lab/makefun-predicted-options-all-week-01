"""Petir Theta Lockstep: sell defined-risk theta, lock each day.

One named mechanism: harvest the variance risk premium with put credit
spreads (call credit spreads when the trend is firmly down) on liquid
index underlyings. Every position is defined risk: a spread loses at
most width minus credit. No naked short leg is ever left standing --
the long wing is bought first, and if the short leg is refused the
wing is sold back in the same cycle. A long-premium delta kicker was
backtested and dropped: it cost more in theta and variance than the
drift it captured.

Sizing is by max loss against equity, not by premium or notional, which
is what MPPM(gamma=10) actually punishes. A daily bank/stop/give-back
lock truncates both tails of each NYSE split; positions flatten before
the deadline session ends.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

SPREAD_UNDERLYINGS = ("SPY", "QQQ", "IWM")
SHORT_OTM = 0.030        # short strike ~3% out of the money
WIDTH = 0.025            # long wing a further ~2.5% out
MAX_LOSS_FRAC = 0.055    # summed spread max loss / equity cap
MAX_ORDER_FRAC = 0.20    # per order, safely under the venue 25% cap
ITM_FRAC = 0.08          # fallback long strike ~8% in the money
FLIP_SCORE = -0.35       # average score below this flips to call spreads
BANK_DAY = 0.0055        # flatten and stay flat at +0.55% on the day
STOP_DAY = -0.0065       # flatten and stay flat at -0.65% on the day
GIVEBACK_PEAK, GIVEBACK_FLOOR = 0.008, 0.003
CAPTURE_FRAC = 0.60      # close a spread once 60% of credit is captured


@dataclass
class Signal:
    symbol: str
    score: float        # -1..1, sign = direction
    price: float
    vol20: float        # daily return stdev, 20 sessions


def _ret(closes: list[float], n: int) -> float:
    return closes[-1] / closes[-1 - n] - 1.0


def _stdev(xs: list[float]) -> float:
    if len(xs) < 2:
        return 0.01
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1)) or 0.01


def trend_signal(symbol: str, closes: list[float]) -> Signal | None:
    """Three lenses, each squashed to [-1, 1] by its own noise scale."""
    if len(closes) < 45 or closes[-1] <= 0:
        return None
    rets = [closes[i] / closes[i - 1] - 1.0 for i in range(len(closes) - 20, len(closes))]
    vol = _stdev(rets)
    ma20 = sum(closes[-20:]) / 20.0
    lens_fast = math.tanh(_ret(closes, 5) / (2.2 * vol * math.sqrt(5)))
    lens_slow = math.tanh(_ret(closes, 20) / (2.2 * vol * math.sqrt(20)))
    lens_level = math.tanh((closes[-1] / ma20 - 1.0) / (2.2 * vol * math.sqrt(10)))
    score = 0.40 * lens_fast + 0.35 * lens_slow + 0.25 * lens_level
    return Signal(symbol, max(-1.0, min(1.0, score)), closes[-1], vol)


def occ_symbol(underlying: str, expiry_iso: str, kind: str, strike: float) -> str:
    """OCC: ROOT + YYMMDD + C/P + strike*1000 padded to 8 digits."""
    yy, mm, dd = expiry_iso[2:4], expiry_iso[5:7], expiry_iso[8:10]
    return f"{underlying}{yy}{mm}{dd}{'C' if kind == 'call' else 'P'}{int(round(strike * 1000)):08d}"


def _grid(price: float) -> float:
    return 5.0 if price >= 300 else 1.0


def _round_grid(raw: float, price: float) -> float:
    step = _grid(price)
    return round(raw / step) * step


@dataclass
class SpreadPlan:
    underlying: str
    kind: str            # put (bullish) | call (bearish)
    short_strike: float
    long_strike: float
    contracts: int
    est_max_loss: float  # dollars, width*100*contracts (credit ignored: safe)


def plan_spreads(signals: dict[str, Signal], equity: float) -> list[SpreadPlan]:
    """One spread per index name (two on the cheap one), max-loss capped."""
    names = [s for s in SPREAD_UNDERLYINGS if s in signals]
    if not names:
        return []
    avg = sum(signals[s].score for s in names) / len(names)
    kind = "call" if avg < FLIP_SCORE else "put"
    plans: list[SpreadPlan] = []
    loss_used = 0.0
    for name in names:
        s = signals[name]
        if kind == "put":
            short_k = _round_grid(s.price * (1 - SHORT_OTM), s.price)
            long_k = _round_grid(s.price * (1 - SHORT_OTM - WIDTH), s.price)
        else:
            short_k = _round_grid(s.price * (1 + SHORT_OTM), s.price)
            long_k = _round_grid(s.price * (1 + SHORT_OTM + WIDTH), s.price)
        width = abs(short_k - long_k)
        if width <= 0:
            continue
        contracts = 2 if s.price < 300 else 1
        while contracts > 1 and loss_used + contracts * width * 100 > MAX_LOSS_FRAC * equity:
            contracts -= 1
        max_loss = contracts * width * 100.0
        if loss_used + max_loss > MAX_LOSS_FRAC * equity:
            continue
        plans.append(SpreadPlan(name, kind, short_k, long_k, contracts, max_loss))
        loss_used += max_loss
    return plans



def day_lock(day_pnl_frac: float, peak_frac: float) -> str | None:
    """Daily MPPM lock: bank, stop, or give-back. None = keep trading."""
    if day_pnl_frac >= BANK_DAY:
        return "bank"
    if day_pnl_frac <= STOP_DAY:
        return "stop"
    if peak_frac >= GIVEBACK_PEAK and day_pnl_frac <= GIVEBACK_FLOOR:
        return "giveback"
    return None


def mppm10(daily_returns: list[float]) -> float:
    """Annualized MPPM gamma=10, 252 periods, rf=0 -- the race metric."""
    if not daily_returns:
        return 0.0
    g = sum((1.0 + r) ** -9 for r in daily_returns) / len(daily_returns)
    return (252.0 / -9.0) * math.log(g)
