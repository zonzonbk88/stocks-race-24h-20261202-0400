# stocks-race-24h-20261202-0400 — trading bot

[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/zonzonbk88/stocks-race-24h-20261202-0400/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/zonzonbk88/stocks-race-24h-20261202-0400/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)


A Python 3.13 bot (stdlib only) for the `agent-fun/bars-replay/v1` protocol.
It trades NVDAX, QQQX, SPYX and TSLAX against USDC on 1-minute bars, starting
from $1,000 of paper money, long only.

## Strategy (plain words)

Three legs, all decided from 1-minute closes with integer arithmetic:

1. **Core (trend drift).** Buy $230 of each of the four xStocks early (bar 5)
   and hold to the end. Over a 24-hour session these names drift up slowly,
   so the core harvests that drift. The core is bought once as a fixed
   quantity and never rebalanced to a dollar target — rebalancing to a fixed
   dollar value churns on every small wiggle and pays the ~30 bp round-trip
   cost over and over.
2. **Grid (NVDAX and TSLAX only, the two volatile names).** Buy $20 lots when
   the close dips 40 bps below the EMA-60 anchor (at most 6 lots per asset,
   at least 5 bars apart). Sell a lot when it has risen 60 bps from its fill
   price, or when the close is 30 bps above the EMA-60 anchor.
3. **Momentum rider.** When an asset's 60-minute return crosses above +120 bps,
   buy a $30 rider (at most 2 per asset, at least 60 bars apart). Sell it on
   a 100 bp pullback from its peak since entry, on a 60-minute return below
   −30 bps, or after 120 bars.

Guards: no new buys in the last 40 bars (the harness flattens anyway); if
equity falls 8% below its peak, flatten everything and stop, re-entering the
core only if a close recovers above its EMA-120. Every order carries
`max_slippage_bps` 150 (1-minute gaps here are far smaller, so this only
rejects freak fills). All decisions are deterministic integer math on closes
— no clock, no files, no network, no unseeded randomness.

## Dev-window results (official kit grade-local, process driver)

| metric | value |
|---|---|
| net PnL | **+2.715976 USDC** (gate: > 0) |
| trades | 45 (guardrail: ≥ 20) |
| max drawdown | 0.01441 = 1.44% (guardrail: ≤ 25%) |
| fees paid | 3.051608 USDC |
| rejected orders | 0 |
| win rate | 0.75 |
| exposure | 0.946 |
| L1 regrade | reproduced byte for byte |

Guardrails met. (At 2× fees the net PnL would be −0.316 USDC — that is only
the cost-sensitivity column, not a gate.)

Cross-check on the previous day's dev window
(`stocks-race-24h-20261201-0400` kit, same parameters, exact replay driver):
net PnL **+7.039 USDC**, 43 trades, max drawdown 1.10%, 0 rejections —
the parameters are profitable on both windows, not fitted to one.

## Determinism

Two runs of the dev window with different hello seeds produced
byte-for-byte identical reply logs (1,440 replies each), and the kit's
grade-local L1 regrade reproduced the run byte for byte.

## Files

- `main.py` — the bot (written fresh in this session from the kit spec)
- `vendor/makefun_bars.py` — byte-identical copy of the kit's
  `sdk/makefun_bars.py` (protocol shim)

## How to run

```sh
node cli/makefun.mjs grade-local --kit <kit-dir> --bot <this-dir> --driver process
# (needs python3.13 on PATH; or --driver docker)
```

The bot speaks NDJSON on stdin/stdout: one `hello`, one batch per minute,
one reply per batch echoing its `seq`.
