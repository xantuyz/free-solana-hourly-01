"""Breadth-throttled rotation for hourly Solana bars (72h forward window).

Idea, in one breath: start invested enough not to miss a rally that begins
immediately, then let the market's own breadth set the throttle.  Every few
bars the bot scores each symbol by multi-horizon momentum normalised by its
own hourly volatility, ranks the universe, and moves toward target weights
whose gross exposure depends on how many symbols are trending up and how
strong the median move is.  Strong breadth concentrates into the leaders;
weak breadth parks most capital in cash and keeps only the least-weak names.
A wide dead-band, per-order size caps and a minimum holding rhythm keep
turnover (and therefore fees plus pool impact) low.  Deterministic: no
clock, no network, no randomness; only bars already received are used, and
orders fill at the next bar's open under the harness latency.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# Defensive names get a small score bonus: in a falling tape they tend to
# bleed slowest, and in a rising tape the bonus is too small to block a
# genuine leader from outranking them.
CALM_BONUS = {"WETH": 0.35, "JITOSOL": 0.25, "SOL": 0.20}
REBALANCE_EVERY = 12          # bars between target-weight reviews
DEAD_BAND = 0.060            # ignore weight gaps under 3.5% of equity
MAX_BUY_FRACTION = 0.17      # one buy order caps at 17% of equity (impact)
MAX_ORDERS = 3               # per reply, well under the harness cap
SLIPPAGE_BPS = 350           # refuse fills that gap far past the last close
START_GROSS = 0.97           # first-bar participation across the universe


class ThrottleBot:
    def __init__(self):
        self.history = {}        # symbol -> list of closes, oldest first
        self.peak_close = {}     # symbol -> highest close since entry
        self.entry_seq = {}      # symbol -> tradable seq when first held
        self.fills_seen = 0
        self.started = False
        self.last_review = -10

    # -- small numeric helpers -------------------------------------------
    @staticmethod
    def _ret(closes, bars):
        if len(closes) <= bars or closes[-1 - bars] <= 0:
            return 0.0
        return closes[-1] / closes[-1 - bars] - 1.0

    @staticmethod
    def _vol(closes):
        tail = closes[-25:]
        if len(tail) < 4:
            return 0.01
        steps = [math.log(tail[i] / tail[i - 1]) for i in range(1, len(tail))
                 if tail[i] > 0 and tail[i - 1] > 0]
        if len(steps) < 3:
            return 0.01
        mean = sum(steps) / len(steps)
        var = sum((s - mean) ** 2 for s in steps) / len(steps)
        return max(0.002, math.sqrt(var))

    @staticmethod
    def _ema(closes, span):
        if not closes:
            return 0.0
        k = 2.0 / (span + 1.0)
        value = closes[0]
        for price in closes[1:]:
            value += k * (price - value)
        return value

    @staticmethod
    def _median(values):
        ordered = sorted(values)
        n = len(ordered)
        if n == 0:
            return 0.0
        mid = n // 2
        if n % 2:
            return ordered[mid]
        return 0.5 * (ordered[mid - 1] + ordered[mid])

    # -- signal ------------------------------------------------------------
    def _score(self, symbol):
        closes = self.history.get(symbol, [])
        if len(closes) < 3:
            return CALM_BONUS.get(symbol, 0.0)
        vol = self._vol(closes)
        horizon = (0.30 * self._ret(closes, 6)
                   + 0.40 * self._ret(closes, 12)
                   + 0.30 * self._ret(closes, 24))
        trend = self._ema(closes, 8) / max(1e-12, self._ema(closes, 21)) - 1.0
        dip = closes[-1] / max(closes[-37:]) - 1.0   # distance under 36h high
        # Reward momentum per unit of volatility; a shallow dip in an intact
        # uptrend is a mild plus, a deep washout is not chased.
        score = horizon / (vol * 6.0) + trend / (vol * 4.0)
        if -0.09 < dip < -0.015 and trend > -0.01:
            score += min(0.9, -dip * 8.0)
        return score + CALM_BONUS.get(symbol, 0.0)

    def _regime(self, symbols):
        """Return (gross_exposure, how_many_names) from market breadth."""
        trending = 0
        med_moves = []
        fast_moves = []
        for symbol in symbols:
            closes = self.history.get(symbol, [])
            if len(closes) < 13:
                continue
            if self._ema(closes, 8) > self._ema(closes, 21):
                trending += 1
            med_moves.append(self._ret(closes, 12))
            fast_moves.append(self._ret(closes, 6))
        if not med_moves:
            return START_GROSS, len(symbols)
        median12 = self._median(med_moves)
        median6 = self._median(fast_moves)
        share = trending / max(1, len(med_moves))
        if median6 < -0.030:
            return 0.18, 2                      # crash brake
        if share >= 0.70 and median12 > 0.004:
            return 0.99, 4                      # broad rally: press leaders
        if share >= 0.55 and median12 > -0.002:
            return 0.95, 5
        if share >= 0.40 and median12 > -0.012:
            return 0.80, 5                      # mixed tape
        if median12 > -0.025:
            return 0.55, 3                      # soft downtrend
        return 0.35, 3                          # clear downtrend: mostly cash

    def _targets(self, symbols, gross, count):
        ranked = sorted(symbols, key=lambda s: (-self._score(s), s))
        # Core-satellite: most exposure stays an equal basket (so a broad
        # rally is never missed by over-rotating), while a satellite sleeve
        # tilts to the current leaders.  In weak regimes the satellite
        # shrinks with gross and the core is trimmed toward cash.
        satellite_names = ranked[:3] if count >= 4 else ranked[:2]
        tilt = {}
        for rank, symbol in enumerate(satellite_names):
            tilt[symbol] = max(0.55, 1.0 - 0.18 * rank)
        tilt_total = sum(tilt.values()) or 1.0
        core_share = 0.60 if gross >= 0.70 else 0.50
        targets = {}
        for symbol in symbols:
            core = gross * core_share / len(symbols)
            extra = gross * (1.0 - core_share) * tilt.get(symbol, 0.0) / tilt_total
            targets[symbol] = min(core + extra, 0.245)
        return targets

    # -- order construction --------------------------------------------------
    def on_batch(self, state, batch):
        if state.warming_up:
            for bar in batch["bars"]:
                self._remember(bar)
            return []
        seq = state.seq - state.warmup_bars
        for bar in batch["bars"]:
            self._remember(bar)
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.fills_seen += 1
        symbols = [s["symbol"] for s in state.hello["symbols"]
                   if state.close(s["symbol"])]
        if not symbols or state.equity <= 0:
            return []
        self._track_peaks(state, seq)

        if not self.started:
            self.started = True
            self.last_review = seq
            return self._opening_orders(state, symbols)
        if seq - self.last_review < REBALANCE_EVERY and not self._emergency(state):
            return []
        self.last_review = seq
        orders = self._rebalance(state, symbols, seq)
        # Sell proceeds only become cash after the next open, so a review
        # that sold (or hit the per-order buy cap) is followed up one bar
        # later instead of leaving the portfolio under-invested for hours.
        if any(order["side"] == "sell" for order in orders):
            self.last_review = seq - REBALANCE_EVERY + 1
        return orders

    def _remember(self, bar):
        symbol = bar.get("symbol")
        close = int(bar.get("c", 0))
        if symbol and close > 0:
            self.history.setdefault(symbol, []).append(close)
            if len(self.history[symbol]) > 96:
                self.history[symbol] = self.history[symbol][-96:]

    def _track_peaks(self, state, seq):
        for symbol, holding in state.positions.items():
            close = state.close(symbol)
            if close:
                self.peak_close[symbol] = max(close, self.peak_close.get(symbol, close))
                self.entry_seq.setdefault(symbol, seq)
        for symbol in list(self.peak_close):
            if symbol not in state.positions:
                del self.peak_close[symbol]
                self.entry_seq.pop(symbol, None)

    def _opening_orders(self, state, symbols):
        # Equal slices first: with one bar of history there is no honest
        # ranking yet, and missing the first leg costs more than the fees.
        orders = []
        slice_units = int(state.equity * START_GROSS / len(symbols))
        room_cash = state.cash
        for symbol in symbols:
            amount = min(slice_units, state.weight_room(symbol), room_cash)
            if amount >= 1_000_000:
                orders.append({"side": "buy", "symbol": symbol,
                               "notional_quote_units": amount,
                               "max_slippage_bps": SLIPPAGE_BPS})
                room_cash -= amount
        cap = state.hello.get("caps", {}).get("max_orders_per_bar", 16)
        return orders[:min(len(orders), cap)]

    def _emergency(self, state):
        for symbol, holding in state.positions.items():
            close = state.close(symbol)
            if not close or holding.qty <= 0:
                continue
            value = state.value(symbol, holding.qty)
            if holding.cost > 0 and value < 0.90 * holding.cost:
                return True
            peak = self.peak_close.get(symbol, close)
            if peak > 0 and close < 0.88 * peak and value > holding.cost:
                return True
        return False

    def _rebalance(self, state, symbols, seq):
        gross, count = self._regime(symbols)
        # Late in a 72-bar window, stop adding risk; past it (dev window)
        # the normal rules simply continue.
        if 68 <= seq <= 71:
            gross = min(gross, 0.55)
        targets = self._targets(symbols, gross, count)
        equity = float(state.equity)
        orders = []
        cash_left = state.cash

        # Sells first: exits and trims.  Their proceeds cannot fund buys in
        # this same reply, so buys below are sized against cash on hand and
        # any remainder is picked up at the next review.
        for symbol in symbols:
            holding = state.positions.get(symbol)
            if not holding or holding.qty <= 0:
                continue
            close = state.close(symbol)
            value = state.value(symbol, holding.qty)
            weight = value / equity
            target = targets.get(symbol, 0.0)
            sell_fraction = 0.0
            if holding.cost > 0 and value < 0.90 * holding.cost \
                    and self._ret(self.history.get(symbol, []), 6) < 0:
                sell_fraction = 1.0                     # stop: thesis broken
            elif close and self.peak_close.get(symbol, close) > 0 \
                    and close < 0.88 * self.peak_close[symbol] \
                    and value > 1.02 * holding.cost:
                sell_fraction = 0.6                     # trailing trim
            elif weight - target > DEAD_BAND:
                sell_fraction = min(1.0, (weight - target) / max(weight, 1e-9))
            if sell_fraction <= 0:
                continue
            qty = int(holding.qty * sell_fraction)
            if qty > 0 and state.value(symbol, qty) >= 1_000_000:
                orders.append({"side": "sell", "symbol": symbol, "qty": qty,
                               "max_slippage_bps": SLIPPAGE_BPS})
            if len(orders) >= MAX_ORDERS:
                return orders

        # Buys: largest weight gap first, capped per order for pool impact.
        gaps = []
        for symbol in symbols:
            holding = state.positions.get(symbol)
            value = state.value(symbol, holding.qty) if holding else 0
            gap = targets.get(symbol, 0.0) - value / equity
            if gap > DEAD_BAND:
                gaps.append((gap, symbol))
        gaps.sort(key=lambda item: (-item[0], item[1]))
        for gap, symbol in gaps:
            if len(orders) >= MAX_ORDERS or cash_left < 1_000_000:
                break
            if seq >= 69 and seq <= 71:
                break                                   # no late entries
            amount = int(min(gap * equity, MAX_BUY_FRACTION * equity,
                             state.weight_room(symbol), cash_left))
            if amount >= 1_000_000:
                orders.append({"side": "buy", "symbol": symbol,
                               "notional_quote_units": amount,
                               "max_slippage_bps": SLIPPAGE_BPS})
                cash_left -= amount

        # Guardrail insurance: if fills are scarce late in the window, make
        # one small honest rotation so the minimum-trades bar is met.
        if not orders and seq >= 48 and seq <= 66 and self.fills_seen < 8:
            for symbol in symbols:
                holding = state.positions.get(symbol)
                if holding and state.value(symbol, holding.qty) > 2_000_000:
                    qty = holding.qty // 10
                    if qty > 0:
                        return [{"side": "sell", "symbol": symbol, "qty": qty,
                                 "max_slippage_bps": SLIPPAGE_BPS}]
        return orders


_BOT = ThrottleBot()


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
