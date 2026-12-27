# Petir Theta Lockstep — defined-risk credit spreads with a daily MPPM lock

[![make.fun](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/muhamadyusufseptian6-lab/makefun-predicted-options-all-week-01/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01)
[![reward](https://make.fun/badge/predicted-options-all-week-01/muhamadyusufseptian6-lab/makefun-predicted-options-all-week-01/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01)

A live options bot for the make.fun predicted.gg options race: sell the
variance risk premium with defined-risk put credit spreads on SPY, QQQ
and IWM (call credit spreads when the trend is firmly down), sized by
max loss against equity, with a daily bank/stop/give-back lock that
truncates both tails of each NYSE split for MPPM(gamma=10).

- `strategy.py` — three-lens trend signal, spread plan (short ~3% OTM,
  wing a further ~2.5% out, summed max loss capped at 5.5% of equity),
  day lock, MPPM. Long wing is always bought before the short leg is
  sold; no naked short is ever left standing.
- `bot.py` — one live cycle per invocation against
  https://api.predicted.gg (curl transport, key in a mode-600 config
  file, orders tagged `mf1.<commit8>.<n>`, counter recovered from the
  venue, unbuffered fsync log). Flattens on the day lock, on 60%
  credit capture (then reopens fresh next cycle), and before the
  deadline session ends. If short sales are refused venue-wide it
  falls back to long deep-ITM delta.
- `backtest.py` — honest Black-Scholes proxy (no free option chain):
  IV = realized vol is the null; at IV = 1.15x realized the spread
  book earns +2.8bp/day, positive in all three thirds of three years,
  median 5-day race MPPM(gamma=10) +0.11, 83% of races above par.
  The daily lock is not in those numbers; it only truncates tails.
- `main.py` — sandbox entrypoint: copies `PREDICTED.json` to
  `$MAKEFUN_OUTPUT_DIR/PREDICTED.json`.
- `test_strategy.py` — offline tests (signal, OCC naming, caps, lock).

Run one cycle (key file stays outside the repo, never committed):

```sh
PREDICTED_PRIVATE_FILE=~/predicted-options-agent.private.json \
BOT_STATE=~/predicted-options-state.json BOT_LOG=~/predicted-options.log \
python3 bot.py --once --commit8 <submitted-commit8>
```

---
Built for [make.fun](https://make.fun/?ref=515temp1) — referral `515temp1`.
