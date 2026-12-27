"""Live cycle for Petir Theta Lockstep on predicted.gg. One cycle per run.

Usage: PREDICTED_PRIVATE_FILE=... BOT_STATE=... BOT_LOG=... \
       python3 bot.py --once --commit8 <submitted-commit8>
       python3 bot.py --status | --signal-only | --flatten-only --commit8 ...

Venue calls go through curl with the agent key in a mode-600 config
file (never argv, never printed): the venue's chunked bodies break
urllib reads with IncompleteRead. Reads retry twice, then the cycle
skips; an order POST is never blind-retried -- orders/positions are
read back first. Every order is tagged mf1.<commit8>.<n> with n
recovered from the venue order list, and logged unbuffered with fsync.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from strategy import (CAPTURE_FRAC, ITM_FRAC, SPREAD_UNDERLYINGS, day_lock,
                      occ_symbol, plan_spreads, trend_signal)

API = "https://api.predicted.gg"
ET = ZoneInfo("America/New_York")
SESSION_DAYS = {"2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04"}
EXPIRY_CANDIDATES = ("2027-01-08", "2027-01-15", "2027-01-22")


class Venue:
    def __init__(self, private_file: str):
        priv = json.load(open(private_file))
        self.handle = priv["handle"]
        fd, self._cfg = tempfile.mkstemp(prefix="pred-curl-")
        os.write(fd, f'header = "Authorization: Bearer {priv["api_key"]}"\n'.encode())
        os.close(fd)
        os.chmod(self._cfg, 0o600)

    def _curl(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
        args = ["curl", "-s", "-m", "25", "-K", self._cfg, "-X", method,
                "-H", "Content-Type: application/json",
                "-w", "\n%{http_code}", f"{API}{path}"]
        if payload is not None:
            args += ["--data-binary", json.dumps(payload)]
        out = subprocess.run(args, capture_output=True, text=True).stdout
        body, _, code = out.rpartition("\n")
        try:
            return int(code or 0), json.loads(body) if body else {}
        except ValueError:
            return int(code or 0), {"raw": body[:300]}

    def get(self, path: str) -> dict:
        last: Exception | None = None
        for _ in range(3):
            try:
                code, data = self._curl("GET", path)
                if code == 200:
                    return data
                last = RuntimeError(f"GET {path} -> {code} {str(data)[:160]}")
            except Exception as exc:  # IncompleteRead family: retry, then skip cycle
                last = exc
            time.sleep(2)
        raise RuntimeError(str(last))

    def post_order(self, payload: dict) -> tuple[int, dict]:
        return self._curl("POST", "/v1/orders", payload)


def fetch_closes(symbol: str) -> list[float]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=6mo&interval=1d"
    out = subprocess.run(["curl", "-s", "-m", "25", "-A", "Mozilla/5.0", url],
                         capture_output=True, text=True, check=True).stdout
    closes = json.loads(out)["chart"]["result"][0]["indicators"]["quote"][0]["close"]
    return [c for c in closes if c]


class Bot:
    def __init__(self, args):
        self.args = args
        self.venue = Venue(os.environ["PREDICTED_PRIVATE_FILE"])
        self.state_path = os.environ.get("BOT_STATE", "bot-state.json")
        self.log_path = os.environ.get("BOT_LOG", "bot-orders.log")
        self.state = (json.load(open(self.state_path))
                      if os.path.exists(self.state_path) else
                      {"counter": 0, "spreads": [], "locked_day": None,
                       "day_key": None, "day_start_equity": None,
                       "peak_frac": 0.0, "short_refusals": 0, "fallback": False})

    def save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self.state, fh, indent=2)
        os.replace(tmp, self.state_path)

    def log(self, msg: str):
        line = f"{datetime.now(timezone.utc).isoformat()} {msg}"
        print(line, flush=True)
        with open(self.log_path, "a") as fh:
            fh.write(line + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def next_tag(self) -> str:
        # Recover the counter from the venue so a lost state file can
        # never reuse a client_order_id (it is the idempotency key).
        try:
            orders = self.venue.get("/v1/orders?limit=500").get("items", [])
            prefix = f"mf1.{self.args.commit8}."
            seen = [int(o["client_order_id"][len(prefix):]) for o in orders
                    if str(o.get("client_order_id", "")).startswith(prefix)
                    and o["client_order_id"][len(prefix):].isdigit()]
            self.state["counter"] = max([self.state["counter"]] + seen)
        except Exception as exc:
            self.log(f"counter recovery skipped: {exc}")
        self.state["counter"] += 1
        return f"mf1.{self.args.commit8}.{self.state['counter']}"

    def place(self, symbol: str, side: str, qty: int, effect: str) -> dict | None:
        tag = self.next_tag()
        payload = {"client_order_id": tag, "symbol": symbol,
                   "asset_class": "option", "side": side, "type": "market",
                   "qty": str(qty), "time_in_force": "day",
                   "position_effect": effect}
        code, data = self.venue.post_order(payload)
        order = data.get("order", data)
        self.log(f"order {tag} {side} {qty} {symbol} {effect} -> http {code} "
                 f"status={order.get('status')} filled={order.get('filled_qty')} "
                 f"avg={order.get('avg_fill_price')} reason={order.get('reason')}")
        self.save()
        if code not in (200, 201, 202):
            return None
        return order

    def positions(self) -> list[dict]:
        return self.venue.get("/v1/positions").get("items", [])

    def equity(self) -> float:
        return float(self.venue.get("/v1/account")["equity"])

    def instrument_ok(self, symbol: str) -> bool:
        try:
            data = self.venue.get(f"/v1/instruments/{symbol}")
            return data.get("status") == "active" and not data.get("close_only")
        except Exception:
            return False

    def resolve_spread_symbols(self, plan) -> tuple[str, str] | None:
        for expiry in EXPIRY_CANDIDATES:
            short = occ_symbol(plan.underlying, expiry, plan.kind, plan.short_strike)
            wing = occ_symbol(plan.underlying, expiry, plan.kind, plan.long_strike)
            if self.instrument_ok(short) and self.instrument_ok(wing):
                return short, wing
        return None

    def close_all(self, reason: str):
        for pos in self.positions():
            qty = float(pos.get("qty", 0))
            if pos.get("asset_class") != "option" or qty == 0:
                continue
            side = "sell" if qty > 0 else "buy"
            self.place(pos["symbol"], side, int(abs(qty)), "close")
        self.state["spreads"] = []
        self.log(f"close_all done ({reason})")
        self.save()

    def open_spreads(self, signals: dict, equity: float):
        for plan in plan_spreads(signals, equity):
            resolved = self.resolve_spread_symbols(plan)
            if not resolved:
                self.log(f"no listed expiry/strikes for {plan.underlying} plan, skip")
                continue
            short, wing = resolved
            # Wing first: defined risk from the first fill, never naked.
            wing_order = self.place(wing, "buy", plan.contracts, "open")
            if not wing_order or float(wing_order.get("filled_qty") or 0) == 0:
                self.log(f"wing not filled {wing}, skip {plan.underlying}")
                continue
            short_order = self.place(short, "sell", plan.contracts, "open")
            if not short_order or float(short_order.get("filled_qty") or 0) == 0:
                self.state["short_refusals"] += 1
                self.log(f"short leg refused {short}; selling wing back "
                         f"(refusals={self.state['short_refusals']})")
                self.place(wing, "sell", plan.contracts, "close")
                if self.state["short_refusals"] >= 2:
                    self.state["fallback"] = True
                self.save()
                continue
            credit = (float(short_order.get("avg_fill_price") or 0)
                      - float(wing_order.get("avg_fill_price") or 0))
            self.state["spreads"].append(
                {"underlying": plan.underlying, "kind": plan.kind,
                 "short": short, "wing": wing, "contracts": plan.contracts,
                 "credit": credit, "opened_day": self.state["day_key"]})
            self.log(f"spread open {plan.underlying} {plan.kind} {short}/{wing} "
                     f"x{plan.contracts} credit/share={credit:.2f}")
            self.save()

    def open_fallback(self, signals: dict):
        """Short sales refused venue-wide: long deep-ITM delta instead."""
        for sym in ("SPY", "QQQ"):
            s = signals.get(sym)
            if not s:
                continue
            kind = "call" if s.score >= 0 else "put"
            raw = s.price * (1 - ITM_FRAC) if kind == "call" else s.price * (1 + ITM_FRAC)
            strike = round(raw / 5.0) * 5.0
            for expiry in EXPIRY_CANDIDATES:
                symbol = occ_symbol(sym, expiry, kind, strike)
                if self.instrument_ok(symbol):
                    self.place(symbol, "buy", 1, "open")
                    break

    def capture_check(self):
        marks = {p["symbol"]: float(p["mark_price"]) for p in self.positions()
                 if p.get("mark_price") is not None}
        keep = []
        for sp in self.state["spreads"]:
            debit = None
            if sp["short"] in marks and sp["wing"] in marks:
                debit = marks[sp["short"]] - marks[sp["wing"]]
            if (debit is not None and sp["credit"] > 0
                    and debit <= (1 - CAPTURE_FRAC) * sp["credit"]
                    and sp["opened_day"] != self.state["day_key"]):
                self.log(f"capture {sp['underlying']} debit={debit:.2f} "
                         f"credit={sp['credit']:.2f}; closing to reopen fresh")
                self.place(sp["short"], "buy", sp["contracts"], "close")
                self.place(sp["wing"], "sell", sp["contracts"], "close")
            else:
                keep.append(sp)
        self.state["spreads"] = keep
        self.save()

    def cycle(self) -> int:
        now_et = datetime.now(ET)
        day_key = now_et.strftime("%Y-%m-%d")
        equity = self.equity()
        positions = self.positions()
        self.log(f"cycle {now_et.isoformat()} equity={equity:.2f} "
                 f"positions={[(p['symbol'], p['qty']) for p in positions]}")
        if self.args.status:
            return 0
        in_session = (day_key in SESSION_DAYS
                      and (9, 35) <= (now_et.hour, now_et.minute) <= (15, 55))
        if self.args.flatten_only or (day_key == "2027-01-04"
                                      and (now_et.hour, now_et.minute) >= (15, 40)):
            if positions:
                self.close_all("flatten")
            return 0
        if not in_session:
            self.log("outside NYSE session; no orders")
            return 0
        if self.state["day_key"] != day_key:
            # Split is close-to-close: start from the last equity seen
            # on the previous session, not this morning's first print.
            start_eq = self.state.get("last_equity") or equity
            self.state.update(day_key=day_key, day_start_equity=start_eq,
                              peak_frac=0.0)
            self.save()
        start = self.state["day_start_equity"] or equity
        day_frac = equity / start - 1.0
        self.state["peak_frac"] = max(self.state["peak_frac"], day_frac)
        lock = day_lock(day_frac, self.state["peak_frac"])
        self.state["last_equity"] = equity
        self.log(f"day_frac={day_frac:+.4%} peak={self.state['peak_frac']:+.4%} lock={lock}")
        if lock and self.state["locked_day"] != day_key:
            self.close_all(f"day lock {lock}")
            self.state["locked_day"] = day_key
            self.save()
            return 0
        if self.state["locked_day"] == day_key:
            self.log("locked for today; staying flat")
            return 0
        signals = {s: sig for s in SPREAD_UNDERLYINGS
                   if (sig := trend_signal(s, fetch_closes(s)))}
        self.log("signals " + " ".join(
            f"{s}:{sig.score:+.2f}@{sig.price:.0f}" for s, sig in signals.items()))
        if self.args.signal_only:
            return 0
        self.capture_check()
        if not self.state["spreads"] and not positions:
            if self.state["fallback"]:
                self.open_fallback(signals)
            else:
                self.open_spreads(signals, equity)
        self.save()
        return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--signal-only", action="store_true")
    ap.add_argument("--flatten-only", action="store_true")
    ap.add_argument("--commit8", default="")
    args = ap.parse_args()
    if not args.status and not args.signal_only and len(args.commit8) != 8:
        print("--commit8 (submitted commit, 8 hex) is required to trade",
              file=sys.stderr)
        return 2
    try:
        return Bot(args).cycle()
    except Exception as exc:
        print(f"cycle skipped: {exc}", file=sys.stderr)
        return 0  # a skipped cycle is recoverable; a crash loop is not


if __name__ == "__main__":
    raise SystemExit(main())
