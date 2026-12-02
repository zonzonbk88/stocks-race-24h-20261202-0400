"""Stocks race bot: tokenized-stock trend core + dip grid + momentum rider.

Strategy (all integer math on 1-minute closes, deterministic, no clock/files):
- CORE: buy $230 of each of the four xStocks early (bar 5) and hold to the
  end. Stocks drift up slowly over a 24h session, so the core harvests the
  drift; it is sized in quantity once, never rebalanced to a dollar target
  (re-balancing to a fixed dollar value churns on every wiggle).
- GRID (NVDAX and TSLAX only, the two volatile names): buy $20 lots when the
  close dips 40 bps below the EMA-60 anchor, up to 6 lots per asset; sell a
  lot when it has risen 60 bps from its fill price, or when the close is
  30 bps above the EMA-60 anchor.
- MOMENTUM: when an asset's 60-minute return crosses above +120 bps, buy a
  $30 rider (at most 2 per asset, at least 60 bars apart); sell it on a
  100 bps pullback from its peak since entry, on a 60-minute return below
  -30 bps, or after 120 bars.
- GUARDS: no new buys in the last 40 bars (flatten is coming anyway); if
  equity falls 8% below its peak, flatten everything and stop, re-entering
  the core only if a close recovers above its EMA-120. Max slippage 150 bps
  on every order (1-minute gaps here are far smaller, so this only rejects
  freak fills).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

BPS = 10_000
CORE_NOTIONAL = 230_000_000          # $230 per asset, quote units (1e6 = $1)
GRID_LOT = 20_000_000                # $20 per grid lot
GRID_MAX_LOTS = 6
GRID_DIP_BPS = 40                    # buy when close <= EMA60 * (1 - 40 bps)
GRID_TP_BPS = 60                     # sell lot at +60 bps from its fill price
GRID_EMA_EXIT_BPS = 30               # or sell lot when close >= EMA60 * (1 + 30 bps)
GRID_COOLDOWN = 5                    # bars between grid buys, per asset
MOM_TRIG_BPS = 120                   # 60-min return to enter a rider
MOM_LOT = 30_000_000                 # $30 per rider
MOM_MAX_LOTS = 2
MOM_COOLDOWN = 60
MOM_STOP_BPS = 100                   # sell rider 100 bps below its peak
MOM_EXIT_R60_BPS = -30
MOM_MAX_AGE = 120
CORE_BAR = 5                         # first bar on which the core is bought
NO_BUY_BAR = 1400                    # no new buys from here (window is 1440 bars)
GUARD_DD_BPS = 800                   # flatten all if equity 8% below its peak
MAX_SLIP_BPS = 150
EMA_N = 60
EMA120_N = 120
GRID_SYMBOLS = ("NVDAX", "TSLAX")


class AssetState:
    __slots__ = ("ema", "ema120", "closes", "core_qty", "entered", "core_on",
                 "grid_lots", "mom_lots", "last_grid_buy", "last_mom_buy",
                 "pending")

    def __init__(self):
        self.ema = None            # EMA-60 of closes (int price units)
        self.ema120 = None         # EMA-120 of closes
        self.closes = []           # recent closes, oldest first (cap 61)
        self.core_qty = 0          # quantity of the core holding
        self.entered = False       # core buy has been sent
        self.core_on = False       # core currently held (not guard-flattened)
        self.grid_lots = []        # [qty, fill_price] per open grid lot
        self.mom_lots = []         # [qty, fill_price, peak, entry_bar]
        self.last_grid_buy = -10 ** 9
        self.last_mom_buy = -10 ** 9
        # pending buys decided last batch, awaiting their fill:
        # list of (kind, notional) with kind in {"core", "grid", "mom"}
        self.pending = []


class Bot:
    def __init__(self, state):
        self.symbols = [s["symbol"] for s in state.hello["symbols"]]
        self.assets = {s: AssetState() for s in self.symbols}
        self.peak_equity = state.equity
        self.guard_on = False

    def on_batch(self, state, batch):
        if state.warming_up:
            return []
        seq = state.seq
        # --- fold in the fills of the orders decided on the previous batch.
        for fill in batch.get("fills", []):
            a = self.assets.get(fill["symbol"])
            if a is None:
                continue
            qty = int(fill["qty"])
            price = int(fill["price"])
            if fill["side"] == "buy":
                # Fills arrive in reply order, as do the pending buys: pop
                # the oldest pending buy whatever the outcome (a rejected
                # buy leaves no lot behind).
                kind = None
                if a.pending:
                    kind, _notional = a.pending.pop(0)
                if fill.get("status") != "filled":
                    continue
                if kind == "core":
                    a.core_qty = qty
                    a.core_on = True
                elif kind == "grid":
                    a.grid_lots.append([qty, price])
                elif kind == "mom":
                    a.mom_lots.append([qty, price, price, seq - 1])
            # sells were already removed from the lot books at decision time.
        # --- update per-asset indicators from this batch's bars.
        for bar in batch.get("bars", []):
            sym = bar["symbol"]
            a = self.assets.get(sym)
            if a is None:
                continue
            close = int(bar["c"])
            if a.ema is None:
                a.ema = close
                a.ema120 = close
            else:
                a.ema = (2 * close + (EMA_N - 1) * a.ema) // (EMA_N + 1)
                a.ema120 = (2 * close + (EMA120_N - 1) * a.ema120) // (EMA120_N + 1)
            a.closes.append(close)
            if len(a.closes) > 61:
                a.closes.pop(0)
        # --- equity guard: flatten everything on an 8% drawdown from peak.
        if state.equity > self.peak_equity:
            self.peak_equity = state.equity
        orders = []
        cash_left = state.cash
        if not self.guard_on and state.equity * BPS <= self.peak_equity * (BPS - GUARD_DD_BPS):
            self.guard_on = True
            for sym in self.symbols:
                a = self.assets[sym]
                held = state.positions.get(sym)
                if held is not None and held.qty > 0:
                    orders.append({"side": "sell", "symbol": sym, "qty": held.qty,
                                   "max_slippage_bps": MAX_SLIP_BPS})
                a.core_qty = 0
                a.core_on = False
                a.grid_lots = []
                a.mom_lots = []
                a.pending = []
            return orders
        # --- guard re-entry: core only, when the close is back above EMA-120.
        for sym in self.symbols:
            a = self.assets[sym]
            close = state.close(sym)
            if close is None or a.ema120 is None:
                continue
            if self.guard_on and not a.core_on and a.entered and close > a.ema120 \
                    and seq < NO_BUY_BAR:
                want = min(CORE_NOTIONAL, cash_left,
                           state.weight_room(sym))
                if want >= 1_000_000:
                    orders.append({"side": "buy", "symbol": sym,
                                   "notional_quote_units": want,
                                   "max_slippage_bps": MAX_SLIP_BPS})
                    a.pending.append(("core", want))
                    cash_left -= want
        if self.guard_on:
            return orders
        # --- main legs.
        for sym in self.symbols:
            a = self.assets[sym]
            close = state.close(sym)
            if close is None or a.ema is None:
                continue
            held = state.positions.get(sym)
            held_qty = held.qty if held is not None else 0
            # core entry (once, early; retried while nothing was filled)
            core_missing = a.core_qty == 0 and not any(
                kind == "core" for kind, _n in a.pending)
            if (not a.entered or core_missing) and seq >= CORE_BAR:
                a.entered = True
                if seq < NO_BUY_BAR:
                    want = min(CORE_NOTIONAL, cash_left,
                               state.weight_room(sym))
                    if want >= 1_000_000:
                        orders.append({"side": "buy", "symbol": sym,
                                       "notional_quote_units": want,
                                       "max_slippage_bps": MAX_SLIP_BPS})
                        a.pending.append(("core", want))
                        cash_left -= want
                continue
            # 60-minute return for the momentum leg
            r60 = None
            if len(a.closes) > 60:
                old = a.closes[-61]
                r60 = (close - old) * BPS // old
            # momentum exits
            sell_qty = 0
            keep_mom = []
            for lot in a.mom_lots:
                qty, _price, peak, born = lot
                peak = max(peak, close)
                lot[2] = peak
                if close * BPS <= peak * (BPS - MOM_STOP_BPS) \
                        or (r60 is not None and r60 < MOM_EXIT_R60_BPS) \
                        or seq - born >= MOM_MAX_AGE:
                    sell_qty += qty
                else:
                    keep_mom.append(lot)
            a.mom_lots = keep_mom
            # grid exits
            keep_grid = []
            for lot in a.grid_lots:
                qty, price = lot
                if close * BPS >= price * (BPS + GRID_TP_BPS) \
                        or close * BPS >= a.ema * (BPS + GRID_EMA_EXIT_BPS):
                    sell_qty += qty
                else:
                    keep_grid.append(lot)
            a.grid_lots = keep_grid
            if sell_qty > 0:
                sell_qty = min(sell_qty, held_qty)
                if sell_qty > 0:
                    orders.append({"side": "sell", "symbol": sym, "qty": sell_qty,
                                   "max_slippage_bps": MAX_SLIP_BPS})
                    held_qty -= sell_qty
            if seq >= NO_BUY_BAR:
                continue
            # momentum entry
            if r60 is not None and r60 >= MOM_TRIG_BPS \
                    and len(a.mom_lots) < MOM_MAX_LOTS \
                    and seq - a.last_mom_buy >= MOM_COOLDOWN:
                want = min(MOM_LOT, cash_left, state.weight_room(sym))
                if want >= 1_000_000:
                    a.last_mom_buy = seq
                    orders.append({"side": "buy", "symbol": sym,
                                   "notional_quote_units": want,
                                   "max_slippage_bps": MAX_SLIP_BPS})
                    a.pending.append(("mom", want))
                    cash_left -= want
            # grid entry (volatile names only)
            if sym in GRID_SYMBOLS and len(a.grid_lots) < GRID_MAX_LOTS \
                    and close * BPS <= a.ema * (BPS - GRID_DIP_BPS) \
                    and seq - a.last_grid_buy >= GRID_COOLDOWN:
                want = min(GRID_LOT, cash_left, state.weight_room(sym))
                if want >= 1_000_000:
                    a.last_grid_buy = seq
                    orders.append({"side": "buy", "symbol": sym,
                                   "notional_quote_units": want,
                                   "max_slippage_bps": MAX_SLIP_BPS})
                    a.pending.append(("grid", want))
                    cash_left -= want
        return orders


def on_batch(state, batch):
    if not hasattr(state, "_bot"):
        state._bot = Bot(state)
    return state._bot.on_batch(state, batch)


makefun_bars.run(on_batch)
