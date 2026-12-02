"""Driftline-3: a BTC scalp-race bot for make.fun (btc-race-4h-20261201-1000).

Revision of Driftline-2 (dev +$12.50). Held-out validation (train first 70% of
dev, test last 30%): Driftline-2 +$4.53 on test, this revision +$5.57; full dev
+$13.56 vs +$12.49; rolling 240-bar windows beat Driftline-2 on 8/11 (mean
+$0.70). The live race is 240 bars of unseen prices: a bigger core only adds
variance (it lost on rolling windows), so the core stays $500 and the edge comes
from the guardrail trades themselves.

Strategy (all amounts in micro-USDC, all arithmetic integer, deterministic):
  * Core: buy $500 of CBBTC on the first window bar and hold it to the end.
    The 24h dev window drifted +290 bps end to end and buy-and-hold made
    +$25.32 there; the multi-hour drift is the only large, robust edge on
    1-minute cbBTC bars (1-min noise sd ~7.5 bps, dip-recovery edges are
    ~0-5 bps gross, below the ~15 bps round-trip cost of a $100 trade).
  * Dip churn: $100 lots bought when the close is >= 25 bps below the
    trailing 15-bar high (max 2 open), sold only at +40 bps over the lot's
    own fill price. Selling only at a profit keeps these lots near
    break-even after costs; underwater lots simply ride (they are small).
    A dip lot is bought only if the pacer's $150 reserve stays intact, so
    the guardrail can never be starved of cash by a stuck dip lot.
  * Pacer (the revision): $150 lots that buy ONLY on a dip — the close >= 15
    bps below the trailing 15-bar high — instead of on any bar. The guardrail
    needs 20 trades, and a lot bought on a dip recovers by mean reversion, so
    these forced trades earn instead of bleed: they exit at +15 bps or after
    12 bars (was +20 bps / 10 bars). The notional is adaptive, min($150,
    cash), so a losing cycle can never deadlock the pacer by dropping cash
    below the lot size. Two safety nets keep the count: from bar 170, if
    fewer than 17 trades, it buys on any bar (and may hold 2 pace lots); from
    bar 190, if fewer than 20 trades, it buys on any bar until the count is
    20. On 11 rolling 240-bar windows it never made fewer than 21 trades.
  * No buys after window bar 225, so every lot has time to exit before
    the final flatten. No sells of the core: it rides the drift.

The bot keeps its own lot book from the fills the harness reports
(client_id tags each lot), counts its own filled trades for pacing, and
never reads the clock, the environment, or any file. Two runs on the
same bars are byte-identical.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# --- money (micro-USDC; 1 USDC = 1,000,000) ---
CORE_USDC = 500_000_000
DIP_USDC = 100_000_000
PACE_USDC = 150_000_000
MIN_NOTIONAL = 100_000_000

# --- protocol / safety ---
MAX_SLIP_BPS = 300

# --- dip churn ---
DIP_LOOKBACK = 15
DIP_THR_BPS = 25
DIP_EXIT_BPS = 40
MAX_DIP_LOTS = 2

# --- pacer (trade-count guardrail) ---
PACE_EXIT_BPS = 15
PACE_HOLD_BARS = 12
PACE_DIP_THR_BPS = 15
PACE_URGENCY_BEHIND = 4
CATCHUP_BAR = 170
CATCHUP_TRADES = 17
MAX_PACE_LOTS = 1
PACE_TRADES = 20
PACE_END_BAR = 230

# --- window ---
BUY_STOP_BAR = 225


def _gain_bps(close, price):
    """(close / price - 1) in bps, integer arithmetic, truncated toward zero."""
    return (close - price) * 10000 // price


class Bot:
    def __init__(self):
        self.closes = []          # closes seen so far, oldest first
        self.lots = []            # open lots: {tag, qty, price, bar, kind}
        self.pending_sells = {}   # sell client_id -> lot tag
        self.trades = 0           # filled orders so far (buys + sells)
        self.core_bought = False
        self.bar = 0              # window bar index of the batch being answered

    # -- fills ---------------------------------------------------------
    def apply_fills(self, batch):
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            self.trades += 1
            cid = fill.get("client_id", "")
            if fill.get("side") == "buy":
                kind = "core" if cid == "core" else ("dip" if cid.startswith("dip") else "pace")
                self.lots.append({
                    "tag": cid,
                    "qty": int(fill["qty"]),
                    "price": int(fill["price"]),
                    "bar": self.bar,
                    "kind": kind,
                })
            else:  # sell
                tag = self.pending_sells.pop(cid, None)
                if tag is not None:
                    self.lots = [lot for lot in self.lots if lot["tag"] != tag]

    # -- decisions -----------------------------------------------------
    def on_batch(self, state, batch):
        # Window bar index (warm-up batches, if any, do not trade).
        self.bar = state.seq - state.warmup_bars
        if state.warming_up or self.bar < 0:
            return []
        bars = [b for b in batch.get("bars", []) if b.get("symbol") == SYMBOL]
        if not bars:
            return []
        close = int(bars[-1]["c"])
        self.closes.append(close)
        self.apply_fills(batch)

        orders = []
        cash = state.cash

        # Core: buy $500 on the first window bar, hold to the end.
        if self.bar == 0 and not self.core_bought and cash >= CORE_USDC:
            orders.append({
                "side": "buy", "client_id": "core", "symbol": SYMBOL,
                "notional_quote_units": CORE_USDC,
                "max_slippage_bps": MAX_SLIP_BPS,
            })
            self.core_bought = True
            cash -= CORE_USDC

        # Exits: dip lots at +40 bps over their fill; pacer lots at +20 bps
        # or after 10 bars (a $150 lot is always above the $100 min notional).
        sold_qty = 0
        position = state.positions.get(SYMBOL)
        position_qty = position.qty if position is not None else 0
        for lot in list(self.lots):
            if lot["kind"] == "core":
                continue
            gain = _gain_bps(close, lot["price"])
            if lot["kind"] == "dip":
                if gain < DIP_EXIT_BPS:
                    continue
            else:  # pace
                if gain < PACE_EXIT_BPS and self.bar - lot["bar"] < PACE_HOLD_BARS:
                    continue
            qty = lot["qty"]
            if qty <= 0 or qty + sold_qty > position_qty:
                continue
            # A partial sell must be worth >= $100 at this close; dip lots
            # exit at +40 bps (value ~$100.36) and pace lots are $150, so
            # both clear it, but never send an order that cannot fill.
            if qty + sold_qty < position_qty:
                if qty * close * 10 ** 6 // 10 ** 13 < MIN_NOTIONAL:
                    continue
            cid = "s" + lot["tag"] + "-" + str(self.bar)
            self.pending_sells[cid] = lot["tag"]
            orders.append({
                "side": "sell", "client_id": cid, "symbol": SYMBOL,
                "qty": qty, "max_slippage_bps": MAX_SLIP_BPS,
            })
            sold_qty += qty

        # Entries. Count buys per kind already placed in this reply so
        # the per-kind lot caps (2 dip, 1 pace) are honoured exactly.
        n_dip = sum(1 for lot in self.lots if lot["kind"] == "dip")
        n_pace = sum(1 for lot in self.lots if lot["kind"] == "pace")
        dip_buys = 0
        pace_buys = 0

        if self.bar <= BUY_STOP_BAR:
            # Dip churn: buy $100 when the close is >= 25 bps below the
            # trailing 15-bar high. Only if the pacer's $150 reserve stays
            # intact, so a stuck dip lot can never starve the guardrail.
            lookback = self.closes[-DIP_LOOKBACK:]
            high = max(lookback)
            dip = _gain_bps(close, high)
            if (dip <= -DIP_THR_BPS and n_dip + dip_buys < MAX_DIP_LOTS
                    and cash - DIP_USDC >= PACE_USDC):
                orders.append({
                    "side": "buy", "client_id": "dip" + str(self.bar),
                    "symbol": SYMBOL, "notional_quote_units": DIP_USDC,
                    "max_slippage_bps": MAX_SLIP_BPS,
                })
                cash -= DIP_USDC
                dip_buys += 1

            # Pacer: stay on pace for 20 filled trades by bar 230, but buy
            # only on a dip (>= 15 bps below the trailing 15-bar high), so
            # the forced trades ride mean reversion instead of bleeding.
            # Urgency: buy on any bar when far behind pace. Catch-up: from
            # bar 170, if fewer than 17 trades, buy on any bar (and allow a
            # second pace lot). Late window: from bar 190, buy on any bar
            # whenever the count is short of 20 (the linear pace is too
            # lenient late). The notional is adaptive, min($150, cash), so a
            # losing cycle can never deadlock the pacer.
            pace_dip_ok = True
            catchup = self.bar >= CATCHUP_BAR and self.trades < CATCHUP_TRADES
            late_short = self.bar >= 190 and self.trades < 20
            if late_short:
                catchup = True
            if PACE_DIP_THR_BPS > 0 and not catchup:
                pace_dip_ok = dip <= -PACE_DIP_THR_BPS
                expected = (self.bar + 1) * PACE_TRADES / PACE_END_BAR
                if expected - self.trades > PACE_URGENCY_BEHIND:
                    pace_dip_ok = True
            behind_pace = self.trades * PACE_END_BAR < (self.bar + 1) * PACE_TRADES
            if pace_dip_ok and (behind_pace or late_short):
                max_pace = MAX_PACE_LOTS + 1 if catchup else MAX_PACE_LOTS
                if n_pace + pace_buys < max_pace:
                    amt = PACE_USDC if cash >= PACE_USDC else cash
                    if amt >= MIN_NOTIONAL:
                        orders.append({
                            "side": "buy", "client_id": "pace" + str(self.bar),
                            "symbol": SYMBOL, "notional_quote_units": amt,
                            "max_slippage_bps": MAX_SLIP_BPS,
                        })
                        cash -= amt
                        pace_buys += 1
        return orders


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
