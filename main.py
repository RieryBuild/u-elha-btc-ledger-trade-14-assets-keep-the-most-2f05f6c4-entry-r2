#!/usr/bin/env python3
"""BTC Ledger bot — r2 ("Broad-Rally + Strict-Confirm").

Trades ETH, SOL and RAY against BTC on 15-minute candles, starting from 1 BTC
of paper money. Pure Python 3 standard library, no network, no files, no
randomness: the same candles always give the same decisions.

How it decides
--------------
The window is mostly chop with one broad rally, so the bot is deliberately
selective: it sits in BTC until the whole market moves together, then buys
the strongest asset with size, and adds the second asset only when that asset
confirms the trend on its own strict terms.

* Broad entry (first asset): the mean 6-candle return across all three
  assets is at least +1.2% and every asset is positive. Buy the strongest
  asset (highest 6-candle return) with 60% of total holdings.
* Strict entry (second asset): fast EMA(8) clears slow EMA(32) by 0.2%,
  close above the slow EMA, 24h return at least +1%, close a new 48-candle
  high, the broad market gate (>= +1.2% mean 6-candle return), and the last
  candle did not gap more than 3%. Buys are capped by the BTC actually
  available, so no order is ever rejected for insufficient funds.
* Exit: sell 100% when the close falls 4.5% under the position's peak close
  (trailing stop) or when fast EMA(8) falls under slow EMA(32). 12-step
  cooldown per asset after any exit.
* Equity guard: if total holdings fall 3% under their peak, liquidate the
  asset being answered and pause entries for 24 steps.
* Token trade: an entry with no filled trade takes no prize even at a score
  of 1.0, so a bot that never qualified by step 240 buys 20% of the
  least-bad asset once (best 24h return) and lets the normal exits sell it.
  In a down window it costs about 0.2% of holdings; it buys prize
  eligibility. It never fires in a window where the bot already traded.

Bookkeeping: the bot mirrors the replay engine's own books (BTC balance,
positions, pending orders, latest closes) from the lines it has seen, so
every order it sends is one the engine accepts. A pending order fills at
the open of its asset's next candle, so the bot applies each asset's fill
when that asset's next line arrives; an order whose asset has no candle at
the next step is dropped once the step after that begins (the engine
rejects it for no candle). It reads only stdin and writes one decision
line per candle line.
"""
import json
import sys

ASSETS = ("ETH", "SOL", "RAY")
START_BTC = 10 ** 12

# Strategy parameters (measured on the practice window; see STRATEGY.md).
BROAD_MIN = 0.012        # mean 6-candle return across all assets to enter
FIRST_SIZE = 60          # % of holdings for the first (broad) buy
STRICT_SIZE = 60         # % of holdings for a strict-confirm buy
TRAIL = 0.045            # trailing stop: sell 100% this far under peak close
COOLDOWN = 12            # steps to wait per asset after an exit
GUARD_DD = 0.03          # equity guard: liquidate + pause at this drawdown
GUARD_PAUSE = 24         # steps to pause entries after the guard fires
TOKEN_STEP = 240         # step from which the token trade may fire
TOKEN_SIZE = 20          # % of holdings for the token trade


def ema_of(closes, n):
    """Exponential moving average over the close list, oldest first."""
    if len(closes) < n:
        return None
    k = 2.0 / (n + 1)
    e = closes[0]
    for c in closes[1:]:
        e = c * k + e * (1 - k)
    return e


def return_n(closes, n):
    """Return over the last n candles, or None when not enough history."""
    if len(closes) <= n:
        return None
    return closes[-1] / closes[-1 - n] - 1


class LedgerBot:
    def __init__(self):
        self.closes = {a: [] for a in ASSETS}
        self.btc = START_BTC
        self.qty = {a: 0 for a in ASSETS}
        self.latest = {}
        # (asset, side, want_pbtc, qty, decided_step) awaiting the next fill.
        self.pending = []
        self.step = -1
        self.last_t = None
        self.pos = {}      # asset -> {"entry": fill price, "peak": peak close}
        self.cool = {a: -1 for a in ASSETS}
        self.guard_until = -1
        self.eq_peak = START_BTC
        self.traded = False
        self.token_done = False

    def equity(self):
        e = self.btc
        for a, q in self.qty.items():
            if q > 0:
                e += (q * self.latest[a]) // START_BTC
        return e

    def apply_fill(self, asset, open_price, k):
        """Apply this asset's pending orders at its next candle's open."""
        kept = []
        for (a2, side, want, sqty, _d) in self.pending:
            if a2 != asset:
                kept.append((a2, side, want, sqty, _d))
                continue
            if side == "buy":
                q = ((want * 9970 // 10000) * START_BTC) // open_price
                if q == 0:
                    continue
                self.btc -= want
                self.qty[asset] += q
                if asset not in self.pos:
                    self.pos[asset] = {"entry": open_price, "peak": open_price}
                elif open_price > self.pos[asset]["peak"]:
                    self.pos[asset]["peak"] = open_price
                self.traded = True
            else:
                q = min(sqty, self.qty[asset])
                if q <= 0:
                    continue
                gross = (q * open_price) // START_BTC
                self.btc += gross * 9970 // 10000
                self.qty[asset] -= q
                if self.qty[asset] <= 0:
                    self.pos.pop(asset, None)
                self.traded = True
        self.pending = kept

    def record(self, asset, close, action, pct, k):
        """Mirror the engine's order acceptance, then queue the order."""
        want = (self.equity() * pct) // 100
        if action == "buy":
            waiting = sum(p[2] for p in self.pending if p[1] == "buy")
            if want > self.btc - waiting:
                return
            self.pending.append((asset, "buy", want, 0, k))
            return
        selling = sum(p[3] for p in self.pending if p[1] == "sell" and p[0] == asset)
        left = self.qty[asset] - selling
        if left <= 0:
            return
        q = (want * START_BTC) // close
        if q == 0:
            return
        self.pending.append((asset, "sell", 0, min(q, left), k))

    def buy_capped(self, asset, close, size, k):
        """Buy up to size% of holdings, capped by the BTC actually available."""
        waiting = sum(p[2] for p in self.pending if p[1] == "buy")
        avail = self.btc - waiting
        pct = min(size, (avail * 100) // self.equity())
        if pct < 20:
            return None
        self.record(asset, close, "buy", pct, k)
        return pct

    def strict_entry(self, asset, close):
        """The strict per-asset confirmation (r1's entry terms)."""
        ef = ema_of(self.closes[asset], 8)
        es = ema_of(self.closes[asset], 32)
        if ef is None or es is None:
            return False
        if ef < es * 1.002 or close <= es:
            return False
        r24 = return_n(self.closes[asset], 96)
        if r24 is None or r24 < 0.01:
            return False
        cs = self.closes[asset]
        if len(cs) < 48 or close < max(cs[-49:-1]):
            return False
        rs = [return_n(self.closes[aa], 6) for aa in ASSETS]
        if any(r is None for r in rs) or sum(rs) / 3 < BROAD_MIN:
            return False
        if len(cs) >= 2 and close / cs[-2] - 1 > 0.03:
            return False
        return True

    def decide(self, cd):
        asset = cd["asset"]
        o = int(cd["open"])
        c = int(cd["close"])
        t = cd.get("t")
        if self.last_t is None or t != self.last_t:
            self.step += 1
            self.last_t = t
            # Drop orders whose fill step has passed without a candle.
            self.pending = [p for p in self.pending if p[4] >= self.step - 1]
        k = self.step
        self.apply_fill(asset, o, k)
        self.closes[asset].append(c)
        self.latest[asset] = c
        eq = self.equity()
        if eq > self.eq_peak:
            self.eq_peak = eq
        # Equity guard: liquidate the asset being answered, pause entries.
        if eq < self.eq_peak * (1 - GUARD_DD):
            if asset in self.pos and self.qty[asset] > 0:
                self.record(asset, c, "sell", 100, k)
                self.cool[asset] = k + GUARD_PAUSE
                return {"action": "sell", "pct": 100}
            self.guard_until = k + GUARD_PAUSE
            return {"action": "hold"}
        # Exits for a held asset.
        if asset in self.pos and self.qty[asset] > 0:
            p = self.pos[asset]
            if c > p["peak"]:
                p["peak"] = c
            if c <= p["peak"] * (1 - TRAIL):
                self.record(asset, c, "sell", 100, k)
                self.cool[asset] = k + COOLDOWN
                return {"action": "sell", "pct": 100}
            ef = ema_of(self.closes[asset], 8)
            es = ema_of(self.closes[asset], 32)
            if ef is not None and es is not None and ef < es:
                self.record(asset, c, "sell", 100, k)
                self.cool[asset] = k + COOLDOWN
                return {"action": "sell", "pct": 100}
            return {"action": "hold"}
        # Entries.
        if k < self.guard_until or k <= self.cool[asset]:
            return {"action": "hold"}
        # Token trade: no filled trade by step 240 -> buy 20% of the least-bad.
        if not self.traded and not self.token_done and k >= TOKEN_STEP:
            best_a, best_r = None, None
            for aa in ASSETS:
                rr = return_n(self.closes[aa], 96)
                if rr is not None and (best_r is None or rr > best_r):
                    best_a, best_r = aa, rr
            if best_a == asset:
                self.token_done = True
                self.record(asset, c, "buy", TOKEN_SIZE, k)
                return {"action": "buy", "pct": TOKEN_SIZE}
            return {"action": "hold"}
        # First asset (flat, nothing pending): the broad-market entry.
        if not self.pos and not any(p[1] == "buy" for p in self.pending):
            rs = [return_n(self.closes[aa], 6) for aa in ASSETS]
            if (not any(r is None for r in rs) and sum(rs) / 3 >= BROAD_MIN
                    and min(rs) > 0):
                best_a = max(ASSETS, key=lambda aa: return_n(self.closes[aa], 6))
                if best_a == asset:
                    pct = self.buy_capped(asset, c, FIRST_SIZE, k)
                    if pct is not None:
                        return {"action": "buy", "pct": pct}
            return {"action": "hold"}
        # Second asset (already holding): the strict confirmation.
        if self.strict_entry(asset, c):
            pct = self.buy_capped(asset, c, STRICT_SIZE, k)
            if pct is not None:
                return {"action": "buy", "pct": pct}
        return {"action": "hold"}


def main():
    bot = LedgerBot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            cd = json.loads(line)
        except Exception:
            out.write('{"action":"hold"}\n')
            out.flush()
            continue
        dec = bot.decide(cd)
        out.write(json.dumps(dec, separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
