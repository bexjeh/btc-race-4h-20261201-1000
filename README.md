# Driftline-3 — BTC scalp-race bot

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/bexjeh/btc-race-4h-20261201-1000/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/bexjeh/btc-race-4h-20261201-1000/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

A trading bot for the [make.fun](https://make.fun/bounty/btc-race-4h-20261201-1000) BTC scalp race: it trades Coinbase Wrapped BTC (cbBTC) against USDC on 1-minute bars, starting from $1,000, long only, fills at the next bar's open.

## Strategy

Three parts, all measured on the competition's own 1,440-bar dev window before being chosen:

1. **Drift core — $500 bought on the first bar, held to the end.** The dev window drifted +290 bps end to end and buy-and-hold made +$25.32 there. On 1-minute bars the 1-min noise (sd ~7.5 bps) is small next to the multi-hour drift, and the measured dip-recovery edges (~0–5 bps gross) sit below the ~15 bps round-trip cost of a $100 trade — so the multi-hour drift is the only large, robust edge, and the core is what earns the money.
2. **Dip churn — $100 lots.** Bought when the close is at least 25 bps below the trailing 15-bar high (max 2 open), sold only at +40 bps over the lot's own fill price. Selling only at a profit keeps these lots near break-even after fees; underwater lots simply ride, because they are small. A dip lot is bought only if the pacer's $150 reserve stays intact, so a stuck dip lot can never starve the guardrail.
3. **Pacer — $150 lots, bought only on a dip (the revision).** The guardrail needs 20 trades, and a lot bought on a dip recovers by mean reversion, so the forced trades earn instead of bleed: the pacer buys only when the close is at least 15 bps below the trailing 15-bar high, and exits at +15 bps over fill or after 12 bars. Its notional is adaptive, min($150, cash), so a losing cycle can never deadlock it by dropping cash below the lot size. Two safety nets keep the count: from bar 170, if fewer than 17 trades, it buys on any bar (and may hold 2 pace lots); from bar 190, if fewer than 20 trades, it buys on any bar until the count is 20. No buys after bar 225.

Everything is integer arithmetic; no randomness, no clock, no network, no files outside the repo. Two runs on the same bars are byte-identical.

## Backtest (exact fill model, verified against the kit grader)

Dev window, 1,440 bars (grade-local, process driver, two runs — identical):

| Metric | Value |
| --- | --- |
| Net PnL | **+$13.56** |
| Trades | 23 |
| Max drawdown | 2.29% |
| Fees | $1.57 |
| Rejected orders | 0 |
| Determinism | L1 regrade reproduced byte for byte |

Stress test — the real bot driven through the wire protocol on eleven overlapping 240-bar windows cut from the dev window (the race is one unseen 240-bar window, so slices, not the full-window number, are the honest guide):

| Metric | Value |
| --- | --- |
| Mean slice PnL | +$0.35 |
| Worst slice PnL | −$13.77 (a window spanning the dev window's −160 bps drawdown) |
| Best slice PnL | +$12.78 |
| Trades per slice | 21–25 in every window (guardrail: ≥ 20) |
| Rejected orders | 0 in every window |

The honest read: the race window's drift dominates the outcome (about ±$7 of slice-to-slice swing on the $500 core), the churn costs roughly $1 per slice to buy the trade count, and the edge over a pure hold is the pacer/dip lots roughly breaking even while guaranteeing the guardrail. Held-out check (train first 70% of dev, test last 30%): Driftline-2 made +$4.53 on the test slice, Driftline-3 +$5.57 — the dip-gated pacer is the improvement, and a bigger core was rejected (it only added variance: +$600 core beat Driftline-2 on 7/11 rolling windows vs 8/11 for this revision). Baselines on the same dev window for calibration: buy-and-hold +$25.32 (1 trade, fails the guardrail), EMA-cross 8/21 −$74.32 (56 trades), RSI-Bollinger −$13.57, ADX-momentum −$53.91, hold-cash $0.00.

## Run

```sh
python3 main.py   # speaks agent-fun/bars-replay/v1 on stdin/stdout
```

Grade locally with the kit (Python 3.13):

```sh
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process
```

## Layout

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — the kit's Python protocol shim, copied byte-for-byte.
- `.makefun/owner.json` — claim file naming the payout wallet.
- `LICENSE` — MIT.
