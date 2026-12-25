# Hourly SOL/USDC Paper-Trading Bot

[![make.fun](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/cafor01/hourly-sol-usdc-paper-bot/rank.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc/cafor01/hourly-sol-usdc-paper-bot/reward.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-hourly-sol-usdc-paper-ec0ccdcc)

A deterministic Python entry for the make.fun **Hourly SOL/USDC Paper Trading
Challenge (Dec 25)**. It reads only the `agent-fun/bars-replay/v1` protocol
lines, uses no network, clock, environment or randomness, and runs twice
byte-identically.

## Strategy summary

- **Trend/momentum screen per symbol:** EMA(5) > EMA(14), close > EMA(14), and
  10-bar momentum above +1.5% (memes FARTCOIN/POPCAT/WIF need +2.0% and enough
  pool depth; SOL/WETH/JITOSOL/RAY get a small ranking bonus and are preferred).
  Every candidate must have >= $1,000,000 depth per hop and low modelled impact.
- **Equal-weight, capped, volatility-aware:** hold at most 4 qualifying names,
  equal-weighted at <= 20% each (25% hard cap respected), then trim toward a
  0.30%/h realized-volatility target with a 0.5 floor; otherwise stay in cash.
- **Low-churn rebalancing:** rebalance at most every 8 bars with a 4% no-trade
  band for drift-only trades; entries and exits are exempt. A tiny scheduled
  rebalance (<= 0.1% of equity) or a 10x-minimum-notional probe tranche
  (10 USDC, <= 0.1% of equity) keeps at least 8 fills over a 72-bar window
  even when the tape is dead flat.
- **Hard risk:** if drawdown from the equity peak reaches 12%, sell everything
  and stay in cash for the rest of the window; this keeps the 25% guardrail
  safe. Routine orders use a 250 bps max-slippage guard; risk cuts use the
  protocol maximum so exposure can always be closed.

The implementation is in [`main.py`](main.py); the vendored SDK shim
[`vendor/makefun_bars.py`](vendor/makefun_bars.py) is a verbatim copy of
`kit/sdk/makefun_bars.py`. Strategy constants and rationale are commented at
the top of `main.py`.

## Running locally

The grader runs `python3 -P -s /bot/main.py`. Locally:

```bash
python3 -P -s entry/main.py < protocol-lines.ndjson
```

The bot replies to every `batch` with `{"type":"reply","seq":N,"orders":[...]}`
on stdout and ignores the final `done`.

## Backtest on the dev dataset

Model: exact integer replay of the bars engine (orders decided on bar k fill at
bar k+1 open, 10 bps fee + 5 bps slippage, constant-product impact against
`o_depth`, max 25% weight, end-of-window flatten at last close vs `c_depth`).
The dev set is 136 hourly bars for seven symbols (FARTCOIN, JITOSOL, POPCAT,
RAY, SOL, WETH, WIF). USDC values are net PnL against 10,000 USDC start; the
buy-and-hold column is equal-weight buy-and-hold over the same window.

| Window | Net PnL | Return | Max DD | Trades | vs B&H | 2x fees Net | 2x Return | 2x DD | 2x vs B&H |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Full dev (136 bars) | -12.80 | -0.13% | 0.69% | 19 | +856.54 | -31.19 | -0.31% | 0.83% | +856.41 |
| First half (0-67) | +17.27 | +0.17% | 0.39% | 13 | +677.52 | +11.15 | +0.11% | 0.41% | +690.08 |
| Second half (68-135) | -0.15 | -0.00% | 0.00% | 8 | +247.04 | -0.23 | -0.00% | 0.00% | +266.47 |
| Rolling 72h (n=6) median | -5.23 | -0.05% | 0.48% max | 8-14 | +394.87 | -6.88 | -0.07% | 0.56% max | +410.00 |
| Rolling 72h worst | -47.65 | -0.48% | 0.48% | 8-14 | -315.48 | -55.64 | -0.56% | 0.56% | -300.93 |

- Buy-and-hold over the same windows: full -8.69%, h1 -6.60%, h2 -2.47%;
  rolling windows -6.86%, -4.14%, +3.82%, -0.60%, -5.09%, -4.23%.
- All tested windows satisfy the guardrails (>= 8 trades, max drawdown <= 25%);
  no orders were rejected. Rolling windows beat B&H in 5 of 6 cases (5 of 6
  at 2x fees). The worst rolling window starts at bar 24, a rally window where
  B&H gained +3.82% while the strategy stayed mostly in cash.
- Dead-flat synthetic 72-bar test: 8 fills of 10 USDC probes, return -0.0012%
  (-0.0020% at 2x fees), max drawdown 0.0012%. The protocol's
  `min_notional_quote_units` is 1 USDC and every filled order counts as a
  trade (flatten closes excluded); probes are sized at 10x the minimum.

Development notes and the one-parameter-at-a-time robustness sweep are in
`work/notes.md` in the development workspace.

## License

MIT — see [`LICENSE`](LICENSE). SPDX-License-Identifier: MIT
