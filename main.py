#!/usr/bin/env python3
"""Make.fun Hourly SOL/USDC Paper Trading Challenge entry.

Strategy in one paragraph: hold an equal-weight basket (up to 4 names, each <= 20%) of the
symbols that are in a positive, liquid trend (EMA(fast) > EMA(slow), close > EMA(slow), and
a 10-hour momentum above a small floor); prefer the 4 core symbols (SOL, WETH, JITOSOL, RAY)
and require memes (FARTCOIN, POPCAT, WIF) to show stronger momentum plus enough pool depth
and low modelled impact. Rebalance at most every 8 bars with a no-trade band, size down when
realized volatility is high, and cut to cash for the rest of the window on a 12% drawdown from
peak. All indicators are computed from the bars delivered by the harness; no network, clock,
environment or randomness is used, so two runs are byte-identical.

Run by the grader: python3 -P -s /bot/main.py
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

# ---------------------------------------------------------------- strategy constants
# All constants are percentage/weight basis points (10_000 = 100%) or bar counts.
EMA_FAST = 5                 # fast EMA hours; 5 vs 14 keeps the trend signal responsive but smooth
EMA_SLOW = 14                # slow EMA hours; needs 15 observations before first entry
MOM_LOOKBACK = 10            # hours used for the trailing momentum score
MOM_THRESHOLD_BPS = 150      # 1.5% trailing 10h return required before a symbol may be held
REBALANCE_BARS = 8           # rebalance at most every 8 bars (within the required 6-12)
NO_TRADE_BAND_BPS = 400      # 4% of equity per symbol dead band for drift-only rebalances
TARGET_WEIGHT_BPS = 2000     # 20% target per symbol (below the 25% hard cap)
SOFT_CAP_BPS = 2000          # 20% per-symbol soft cap enforced before sending buys
MAX_SYMBOLS = 4              # at most 4 held names; equal weight <= 20% each
CORE_BONUS_BPS = 200         # ranking bonus for SOL/WETH/JITOSOL/RAY (prefer core)
MEME_MIN_MOM_BPS = 200       # memes need >= 2% 10h momentum (stronger trend) to qualify
VOL_TARGET_BPS = 30          # 0.30% hourly realized-vol target for volatility-aware sizing
VOL_FLOOR_NUM = 1            # volatility size scalar floor = VOL_FLOOR_NUM / VOL_FLOOR_DEN (0.5)
VOL_FLOOR_DEN = 2
MIN_DEPTH_USDC = 1_000_000   # minimum pool depth per hop in USDC (all 7 pass at ~1.6M+)
MAX_IMPACT_BPS = 25          # reject a symbol if a 25% trade would pay > 25 bps impact
MAX_SLIPPAGE_BPS = 250       # routine order slippage guard vs latest close (costs + impact)
RISK_MAX_SLIPPAGE_BPS = 10000  # risk cuts may fill through any gap (engine max)
DD_CUT_BPS = 1200            # 12% drawdown from peak -> cut all exposure to cash for the rest
MIN_TRADES = 8               # guardrail trade floor the activity logic guarantees
MICRO_BPS = 10               # tiny scheduled rebalance size for the activity floor
PROBE_NOTIONAL_MULT = 10     # probe tranche floor = 10x the protocol minimum notional (10 USDC)
PROBE_MAX_BPS = 10           # probe tranche = max(10x min notional, 0.1% of equity)
MAX_ORDERS_PER_BAR = 16      # protocol cap (and our own reply cap)

USDC_UNITS = 1_000_000       # quote_scale 6: raw USDC units per USDC
BPS = 10_000
CORE = ("SOL", "WETH", "JITOSOL", "RAY")
MEMES = ("FARTCOIN", "POPCAT", "WIF")


def _ema_scaled(series, n, scale=1_000_000):
    """Integer EMA scaled by ``scale``: deterministic across platforms (no float rounding)."""
    e = int(series[0]) * scale
    for x in series[1:]:
        e = (2 * int(x) * scale + (n - 1) * e) // (n + 1)
    return e


class Strategy:
    """Deterministic state machine called once per batch (bar close)."""

    def __init__(self, hello):
        self.hello = hello
        self.syms = [s["symbol"] for s in hello["symbols"]]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.max_weight_bps = int(hello["caps"]["max_weight_bps"])
        self.hist = {s: [] for s in self.syms}
        self.peak = int(hello["capital"]["quote_units"])
        self.risk_off = False
        self.steps = 0
        self.last_rebalance = None
        self.filled_trades = 0
        self.accepted_pending = 0

    # -- helpers ---------------------------------------------------------
    def _incumbent_trades(self, batch):
        """Count fills resolved in this batch (already-known bot orders, flatten excluded)."""
        delivered = batch.get("fills", [])
        for f in delivered:
            if f.get("status") == "filled" and not str(f.get("client_id", "")).startswith("_"):
                self.filled_trades += 1
        if delivered:
            self.accepted_pending = max(0, self.accepted_pending - len(delivered))

    def _deepest_core(self, state):
        for sym in CORE:
            if sym not in self.syms:
                continue
            depth = state.depth_at(sym)
            if depth is not None and min(depth) >= MIN_DEPTH_USDC * USDC_UNITS:
                return sym
        return None

    def _risk_off_orders(self, state, equity):
        """Cut every position to cash; probe minimum-notional only if the 8-trade floor needs it."""
        orders = []
        for sym in self.syms:
            h = state.positions.get(sym)
            if h is not None and h.qty > 0:
                orders.append({
                    "side": "sell", "symbol": sym, "qty": h.qty,
                    "max_slippage_bps": RISK_MAX_SLIPPAGE_BPS,
                })
        projected = self.filled_trades + self.accepted_pending + len(orders)
        if projected < MIN_TRADES and not orders:
            probe_sym = self._deepest_core(state)
            if probe_sym is not None:
                probe_floor = max(self.min_notional * PROBE_NOTIONAL_MULT, equity * PROBE_MAX_BPS // BPS)
                h = state.positions.get(probe_sym)
                if h is not None and h.qty > 0:
                    orders.append({
                        "side": "sell", "symbol": probe_sym, "qty": h.qty,
                        "max_slippage_bps": RISK_MAX_SLIPPAGE_BPS,
                    })
                elif state.cash >= self.min_notional:
                    notional = min(probe_floor, state.cash)
                    if notional >= self.min_notional:
                        orders.append({
                            "side": "buy", "symbol": probe_sym,
                            "notional_quote_units": notional,
                            "max_slippage_bps": RISK_MAX_SLIPPAGE_BPS,
                        })
        return orders[:MAX_ORDERS_PER_BAR]

    def _screen(self, state, equity):
        """Return (scores, eligible) for every symbol using only seen closes and latest depth/impact."""
        scores = {}
        eligible = {}
        for sym in self.syms:
            h = self.hist[sym]
            if len(h) < EMA_SLOW or len(h) <= MOM_LOOKBACK:
                scores[sym] = -10**18
                eligible[sym] = False
                continue
            fast = _ema_scaled(h, EMA_FAST)
            slow = _ema_scaled(h, EMA_SLOW)
            prev = h[-1 - MOM_LOOKBACK]
            mom_bps = (h[-1] - prev) * BPS // prev if prev > 0 else 0
            is_core = sym in CORE
            scores[sym] = mom_bps + (CORE_BONUS_BPS if is_core else 0)
            depth = state.depth_at(sym)
            depth_ok = depth is not None and min(depth) >= MIN_DEPTH_USDC * USDC_UNITS
            target_notional = equity * self.max_weight_bps // BPS
            impact = state.impact_bps(sym, target_notional) if target_notional > 0 else None
            impact_ok = impact is not None and impact <= MAX_IMPACT_BPS
            ok = (fast > slow) and (h[-1] * 1_000_000 > slow) and (mom_bps > MOM_THRESHOLD_BPS)
            if not is_core:
                ok = ok and (mom_bps >= MEME_MIN_MOM_BPS)
            eligible[sym] = ok and depth_ok and impact_ok
        return scores, eligible

    def _target_weights(self, chosen, equity):
        """Equal-weight <= 20%, then volatility-aware downsizing (floored) by recent hourly vol."""
        k = len(chosen)
        if k == 0:
            return {}
        weight_bps = min(self.max_weight_bps, TARGET_WEIGHT_BPS, BPS // k)
        weights = {}
        for sym in chosen:
            w = weight_bps
            h = self.hist[sym]
            # Realized hourly volatility in integer basis points (population stdev).
            n = min(24, len(h) - 1)
            rets = []
            for i in range(len(h) - n, len(h)):
                if h[i - 1] > 0:
                    rets.append((h[i] - h[i - 1]) * BPS // h[i - 1])
            if len(rets) >= 2:
                total = sum(rets)
                # sum((n*r - total)^2) = n^2 * sum((r - mean)^2); population variance = that / n^3.
                sq = sum((len(rets) * r - total) ** 2 for r in rets)
                sd_bps = _isqrt(sq // (len(rets) ** 3))
                if sd_bps > 0:
                    # scalar = VOL_TARGET_BPS / sd_bps, floored at VOL_FLOOR_NUM / VOL_FLOOR_DEN.
                    floor_w = weight_bps * VOL_FLOOR_NUM // VOL_FLOOR_DEN
                    scaled_w = weight_bps * VOL_TARGET_BPS // sd_bps
                    w = min(weight_bps, max(floor_w, scaled_w))
            weights[sym] = w
        return weights

    # -- main callback ---------------------------------------------------
    def on_batch(self, state, batch):
        self._incumbent_trades(batch)
        for bar in batch.get("bars", []):
            sym = bar["symbol"]
            if sym in self.hist:
                self.hist[sym].append(int(bar["c"]))
        if state.warming_up:
            return []

        self.steps += 1
        equity = state.equity
        if equity > self.peak:
            self.peak = equity
        dd_bps = 0 if self.peak <= 0 else (self.peak - equity) * BPS // self.peak

        # Hard risk: drawdown from peak >= 12% cuts exposure to cash for the rest of the
        # window. The latch is permanent so a rebound cannot re-risk the 25% guardrail.
        if not self.risk_off and dd_bps >= DD_CUT_BPS:
            self.risk_off = True
        if self.risk_off:
            out_orders = self._risk_off_orders(state, equity)
            self.accepted_pending = len(out_orders)
            return out_orders

        # Indicator warm-up: need EMA_SLOW closes and a full momentum lookback.
        if len(self.hist[self.syms[0]]) < EMA_SLOW:
            self.accepted_pending = 0
            return []
        # Rebalance cadence (at most once every REBALANCE_BARS bars).
        if self.last_rebalance is not None and self.steps - self.last_rebalance < REBALANCE_BARS:
            self.accepted_pending = 0
            return []
        self.last_rebalance = self.steps

        scores, eligible = self._screen(state, equity)
        ranked = sorted(self.syms, key=lambda s: (-scores[s], s))
        chosen = [s for s in ranked if eligible[s]][:MAX_SYMBOLS]
        target_weights = self._target_weights(chosen, equity)
        target_values = {s: equity * target_weights[s] // BPS for s in chosen}
        soft_cap_value = equity * min(SOFT_CAP_BPS, self.max_weight_bps) // BPS
        band_value = equity * NO_TRADE_BAND_BPS // BPS

        orders = []
        planned_by = {}
        cash_budget = state.cash
        exit_symbols = set()

        # 1. Exits: held symbols no longer selected.
        for sym in self.syms:
            h = state.positions.get(sym)
            if h is not None and h.qty > 0 and sym not in target_values:
                orders.append({
                    "side": "sell", "symbol": sym, "qty": h.qty,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
                exit_symbols.add(sym)

        # 2. Rebalance / entries with a no-trade band and per-symbol soft cap.
        buy_orders = []
        for sym in sorted(chosen):
            h = state.positions.get(sym)
            cur_qty = h.qty if h else 0
            cur_value = state.value(sym, cur_qty) if cur_qty else 0
            target_value = target_values[sym]
            diff = target_value - cur_value
            if cur_qty == 0:
                if cash_budget < self.min_notional:
                    continue
                room = soft_cap_value - cur_value
                notional = min(diff, cash_budget, room)
                if notional >= self.min_notional:
                    buy_orders.append((sym, notional))
                    planned_by[sym] = planned_by.get(sym, 0) + notional
                    cash_budget -= notional
            elif cur_value > soft_cap_value:
                qty_target = cur_qty * target_value // cur_value if cur_value > 0 else 0
                qty_sell = cur_qty - qty_target
                if qty_sell > 0:
                    v = state.value(sym, qty_sell)
                    if qty_sell == cur_qty or v >= self.min_notional:
                        orders.append({
                            "side": "sell", "symbol": sym, "qty": qty_sell,
                            "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        })
                        planned_by[sym] = planned_by.get(sym, 0) - v
            elif diff >= band_value:
                room = soft_cap_value - cur_value - planned_by.get(sym, 0)
                notional = min(diff, cash_budget, room)
                if notional >= self.min_notional:
                    buy_orders.append((sym, notional))
                    planned_by[sym] = planned_by.get(sym, 0) + notional
                    cash_budget -= notional
            elif -diff >= band_value:
                qty_target = cur_qty * target_value // cur_value if cur_value > 0 else 0
                qty_sell = cur_qty - qty_target
                if qty_sell > 0:
                    v = state.value(sym, qty_sell)
                    if qty_sell == cur_qty or v >= self.min_notional:
                        orders.append({
                            "side": "sell", "symbol": sym, "qty": qty_sell,
                            "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        })
                        planned_by[sym] = planned_by.get(sym, 0) - v

        # 3. Activity floor: if projected fills are below MIN_TRADES, make one tiny scheduled
        # rebalance (<= MICRO_BPS of equity) per rebalance bar until the floor is covered.
        projected = self.filled_trades + self.accepted_pending + len(orders) + len(buy_orders)
        if projected < MIN_TRADES:
            micro_notional = max(self.min_notional, equity * MICRO_BPS // BPS)
            if chosen:
                cand = None
                for sym in sorted(chosen):
                    h = state.positions.get(sym)
                    cur_qty = h.qty if h else 0
                    cur_value = state.value(sym, cur_qty) if cur_qty else 0
                    room = soft_cap_value - cur_value - planned_by.get(sym, 0)
                    if room >= self.min_notional and cash_budget >= self.min_notional:
                        if cand is None or room > cand[2]:
                            cand = (sym, cur_value, room)
                if cand is not None:
                    sym, cur_value, room = cand
                    notional = min(micro_notional, room, cash_budget)
                    if notional >= self.min_notional:
                        buy_orders.append((sym, notional))
                        planned_by[sym] = planned_by.get(sym, 0) + notional
                        cash_budget -= notional
                else:
                    held = [
                        (sym, state.positions[sym].qty)
                        for sym in chosen
                        if sym in state.positions and state.positions[sym].qty > 0
                    ]
                    if held:
                        held.sort(key=lambda x: (-state.value(x[0], x[1]), x[0]))
                        sym, qty = held[0]
                        v = state.value(sym, qty)
                        qty_sell = qty * micro_notional // v if v > 0 else 0
                        qty_sell = max(1, min(qty, qty_sell))
                        if qty_sell > 0 and (qty_sell == qty or state.value(sym, qty_sell) >= self.min_notional):
                            orders.append({
                                "side": "sell", "symbol": sym, "qty": qty_sell,
                                "max_slippage_bps": MAX_SLIPPAGE_BPS,
                            })
            else:
                # No positive-trend name: tiny alternating probe in a deep symbol (<= 0.1%).
                fb = None
                for sym in ranked:
                    depth = state.depth_at(sym)
                    if depth is not None and min(depth) >= MIN_DEPTH_USDC * USDC_UNITS:
                        fb = sym
                        break
                if fb is not None and fb not in exit_symbols:
                    h = state.positions.get(fb)
                    cur_qty = h.qty if h else 0
                    cur_value = state.value(fb, cur_qty) if cur_qty else 0
                    fb_target = max(self.min_notional * PROBE_NOTIONAL_MULT, equity * PROBE_MAX_BPS // BPS)
                    if cur_value * 2 < fb_target and cash_budget >= self.min_notional:
                        notional = min(fb_target - cur_value, micro_notional, cash_budget)
                        if notional >= self.min_notional:
                            buy_orders.append((fb, notional))
                            planned_by[fb] = planned_by.get(fb, 0) + notional
                            cash_budget -= notional
                    elif cur_qty > 0:
                        orders.append({
                            "side": "sell", "symbol": fb, "qty": cur_qty,
                            "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        })

        for sym, notional in buy_orders:
            orders.append({
                "side": "buy", "symbol": sym, "notional_quote_units": notional,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
        out_orders = orders[:MAX_ORDERS_PER_BAR]
        self.accepted_pending = len(out_orders)
        return out_orders


def _isqrt(n):
    """Deterministic integer square root (floor)."""
    if n <= 0:
        return 0
    x = n
    y = (x + 1) // 2
    while y < x:
        x = y
        y = (x + n // x) // 2
    return x


def main():
    holder = {}

    def on_batch(state, batch):
        if "strategy" not in holder:
            holder["strategy"] = Strategy(state.hello)
        return holder["strategy"].on_batch(state, batch)

    makefun_bars.run(on_batch)


if __name__ == "__main__":
    main()
