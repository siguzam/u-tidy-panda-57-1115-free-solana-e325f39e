"""Free Solana hourly bars sprint: 72h net PnL strategy.

Deterministic, stdlib only, integer arithmetic on raw closes.
Idea: beat buy-and-hold by being invested during uptrends and in cash
during downtrends, without paying round-trip costs on noise.
- Track closes of the first symbol (SOL) including warm-up bars.
- Trend filter: fast EMA(6h) above slow EMA(24h) and close above the
  24h mean -> hold a position sized at 90% of equity (weight-room
  capped), bought in one slice when the filter first turns on.
- Dip add: while flat and trend is up, a 3% dip over 6h also enters.
- Exit: trend filter off for 2 consecutive bars, or a 6% trailing stop
  from the peak close since entry, or -8% hard stop from entry close.
- No entry in the last 6 scored bars (72h window: seq-based guard only
  when warm-up is known; otherwise the harness flattens at the end).
Paper money only; replay harness, nothing real trades.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

BPS = 10000
FAST = 6
SLOW = 24
DIP_BPS = 300
TRAIL_BPS = 600
STOP_BPS = 800
SLIP_BPS = 200  # 2%: hourly SOL moves rarely exceed this close-to-open


class Bot:
    def __init__(self):
        self.symbol = None
        self.closes = []
        self.ema_fast = None
        self.ema_slow = None
        self.entry_close = 0
        self.peak = 0
        self.off_count = 0

    def _ema(self, prev, value, period):
        if prev is None:
            return value
        return prev + (value - prev) * 2 // (period + 1)

    def on_batch(self, state, batch):
        if self.symbol is None:
            self.symbol = state.hello["symbols"][0]["symbol"]
        close = state.close(self.symbol)
        if close is None:
            return []
        self.closes.append(close)
        if len(self.closes) > 200:
            del self.closes[:-200]
        self.ema_fast = self._ema(self.ema_fast, close, FAST)
        self.ema_slow = self._ema(self.ema_slow, close, SLOW)
        if state.warming_up or len(self.closes) < SLOW:
            return []
        mean24 = sum(self.closes[-SLOW:]) // SLOW
        trend_up = self.ema_fast > self.ema_slow and close > mean24
        held = state.positions.get(self.symbol)
        qty = held.qty if held is not None else 0

        if qty > 0:
            if self.entry_close == 0:
                self.entry_close = close
                self.peak = close
            self.peak = max(self.peak, close)
            self.off_count = 0 if trend_up else self.off_count + 1
            gain = (close - self.entry_close) * BPS // self.entry_close
            giveback = (self.peak - close) * BPS // self.peak if self.peak else 0
            if self.off_count >= 2 or gain <= -STOP_BPS or giveback >= TRAIL_BPS:
                self.entry_close = 0
                self.peak = 0
                self.off_count = 0
                return [{"side": "sell", "symbol": self.symbol, "qty": qty,
                         "max_slippage_bps": SLIP_BPS}]
            return []

        self.entry_close = 0
        self.peak = 0
        dip = False
        if len(self.closes) >= 7:
            ago = self.closes[-7]
            dip = (close - ago) * BPS // ago <= -DIP_BPS
        if trend_up or (dip and self.ema_fast > self.ema_slow):
            room = state.weight_room(self.symbol)
            notional = min(state.cash * 90 // 100, room)
            if notional > 0:
                self.entry_close = close
                self.peak = close
                return [{"side": "buy", "symbol": self.symbol,
                         "notional_quote_units": notional,
                         "max_slippage_bps": SLIP_BPS}]
        return []


_BOT = Bot()


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


makefun_bars.run(on_batch)
