# AGENT.md — Petir Theta Lockstep

- Entry: `main.py` only (copies PREDICTED.json to $MAKEFUN_OUTPUT_DIR).
- Live bot: `bot.py --once --commit8 <submitted-commit8>`, one cycle per
  run during NYSE sessions; `--status`, `--signal-only`, `--flatten-only`.
- Strategy: defined-risk SPY/QQQ/IWM credit spreads sized by max loss,
  daily bank/stop/give-back lock, 60% capture rotation, flatten before
  the 2027-01-04 session ends. Wing first, never naked short.
- Keys live outside the repo (PREDICTED_PRIVATE_FILE); never commit them.
- Do not commit after the first tagged order without telling the owner:
  the mf1.<commit8>.<n> tag must match the submitted commit.
