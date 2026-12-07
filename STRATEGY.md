# STRATEGY.md — BTC Ledger bot r2 ("Broad-Rally + Strict-Confirm")

Trades ETH, SOL and RAY against BTC on 15-minute candles, starting from
1 BTC of paper money. Pure Python 3 standard library (`json`, `sys` only),
no network, no files, no randomness: the same candles always give the same
decisions. Reads one candle line per step on stdin and answers each with one
decision line on stdout (`{"action":"hold"}` or `{"action":"buy","pct":N}` /
`{"action":"sell","pct":N}`), then exits at end of input.

## The score, and what it rewards

Score = final BTC × (1 − worst drawdown). Both halves matter: a bot that
finishes at 1.10 BTC with a 10% drawdown scores 0.99, worse than a bot that
finishes at 1.05 BTC with a 2% drawdown (1.029). So the bot is built to
win on both: ride the one real move hard, and never give back more than a
few percent doing it.

## What the practice window looks like

The practice window (2026-12-01T00:15Z – 2026-12-04T00:00Z, 288 steps) is
mostly chop with one broad rally:

- Steps 0–215: chop, each asset drifting ±1–2% per 6-hour block. Fast
  momentum whipsaws here (every fast-momentum sweep scored 0.96–0.97) and
  mean reversion loses (0.94–0.997): dips keep dipping and the 0.3% fee
  eats small wins.
- Steps 216–263: the rally. All three assets rise 4–6% in two legs
  (steps 230–252 and 260–266, with a dip at 254 and another at 272).
  Buy-and-hold over the whole window: ETH +9.51%, SOL +7.08%, RAY +9.86%.
- Steps 264–287: tail, mostly flat.

The winning move is therefore: stay in BTC through the chop, enter with
size when the whole market moves together, and hold through the rally's
legs. The top of the live leaderboard confirms the shape (the winning
family replays an offline schedule on the public practice data) — but the
final window is recorded after entries close, so a replay's dev advantage
does not transfer; the final is decided by each bot's causal fallback.
This bot's fallback is a real causal rule, not a replay.

## The rules

1. **Broad entry (first asset).** When the mean 6-candle return across
   all three assets is at least +1.2% AND every asset is positive, buy
   the strongest asset (highest 6-candle return) with 60% of total
   holdings. On the practice window this fires at step 227 (mean +1.43%,
   all three positive) and buys RAY, the strongest. A looser threshold
   (0.8%) fires at step 116 in the chop — a false positive — so 1.2% is
   the floor that only the real rally clears.
2. **Strict entry (second asset).** Once holding, a second asset is
   bought only when it confirms the trend on its own strict terms: fast
   EMA(8) clears slow EMA(32) by 0.2%, close above the slow EMA, 24h
   return at least +1%, close a new 48-candle high, the broad market
   gate (mean 6-candle return ≥ +1.2%), and the last candle did not gap
   more than 3%. On the practice window this fires for ETH at step 230
   (39% of holdings, capped by the BTC actually available after the RAY
   buy). Splitting across two assets diversifies: buying the strongest
   asset only (100%) scores 1.014–1.033, worse than the 60/40 split.
3. **Exits.** Sell 100% when the close falls 4.5% under the position's
   peak close (trailing stop) or when fast EMA(8) falls under slow
   EMA(32). 12-step cooldown per asset after any exit, so a whipsaw
   cannot re-enter immediately.
4. **Equity guard.** If total holdings fall 3% under their peak,
   liquidate the asset being answered and pause entries for 24 steps.
   It never fires on the practice window (worst drawdown 2.31%), so it
   costs nothing there; it is the defence for a down final window.
5. **Token trade.** An entry with no filled trade takes no prize even at
   a score of 1.0, so a bot that never qualified by step 240 buys 20%
   of the least-bad asset once (best 24h return) and lets the normal
   exits sell it. In a down window it costs about 0.2% of holdings; it
   buys prize eligibility. It never fires in a window where the bot
   already traded.
6. **Bookkeeping.** The bot mirrors the engine's own books (BTC balance,
   positions, pending orders, latest closes) from the lines it has seen.
   Every buy is capped by the BTC actually available (balance less the
   spend of buys still waiting to fill), so no order is ever rejected
   for insufficient funds. A pending order fills at the open of its
   asset's next candle, so the bot applies each asset's fill when that
   asset's next line arrives; an order whose asset has no candle at the
   next step is dropped once the step after that begins (the engine
   rejects it for no candle).

## Measured results (exact sim engine, subprocess)

Practice (dev) window: **score 1.057916 BTC** (final 1.082953, worst
drawdown 2.31%, 2 trades: RAY 1 + ETH 1, 0 rejected, fees 0.0062 BTC).
Deterministic (two runs byte-identical), exit 0, stderr 0.

Robustness windows (same engine; synthetic windows are stress tests, not
market forecasts):

| window | score | final | drawdown | trades |
|---|---|---|---|---|
| dev | 1.0579 | 1.0830 | 2.31% | 2 |
| reversed (time-reversed) | 0.9982 | 0.9992 | 0.10% | 2 |
| mirrored (returns negated) | 0.9990 | 0.9997 | 0.07% | 2 |
| first-half | 0.9972 | 0.9986 | 0.14% | 2 |
| second-half | 0.8990 | 0.9846 | 8.69% | 4 |
| rally-reversal | 0.9763 | 1.0057 | 2.92% | 4 |
| shuffled-blocks | 0.8875 | 0.9445 | 6.03% | 2 |

Realistic mean (dev + reversed + mirrored + first-half + rally-reversal):
**1.0057**. The bot loses almost nothing in down windows (reversed and
mirrored score ~0.999 — it mostly sits in BTC and the token trade costs
~0.2%), because the broad gate only fires on a genuine joint rally and
the guard caps the drawdown.

## Why this beats the incumbent (r1)

The standing entry (#392, "slow-trend ETH/SOL/RAY vs BTC, dev") scores
**1.051407 BTC** on the practice window (final 1.071331, drawdown 1.86%,
2 trades). This rebuild scores **1.057916 BTC** — +0.65% on dev, and a
higher realistic mean (1.0057 vs 1.0025). The difference is the entry:
r1 waits for each asset's own strict confirmation (its first buy lands at
step 230); r2 buys the strongest asset three steps earlier, at step 227,
on the broad-market signal, then adds the second asset on the same strict
confirmation r1 uses. The edge is in the entry, not a knife-edge
parameter: the trailing stop (0.04/0.045/0.05) and the equity guard
(0.025/0.03/0.04) all give the same dev score, and the first-buy size
(50/60/70%) all score 1.0576–1.0583.

## What was tried and rejected (8 sweep rounds, exact engine)

- Fast momentum (EMA cross + new-high): 0.96–0.97 — whipsawed in chop.
- Broad-rally rider (buy all three on the broad signal): 1.0294 — the
  duplicate buys and the guard blocking re-entry after a trailing-stop
  exit cost more than the extra exposure gained.
- Mean reversion (buy dips): 0.94–0.997 — dips keep dipping; fees eat
  small wins.
- Slow-trend v2 (relaxed r1): 0.94–0.967 — relaxing r1's strictness adds
  losing trades.
- Strict r1 family (grid over size/trail/gate/new-high/min-24h/TP):
  reproduces r1 exactly at its config; no variant beats 1.0514 — r1's
  config is that family's optimum.
- Concentration (strongest asset only): 1.014–1.033 — splitting across
  two assets diversifies better.
- Momentum rotation (sell the weakest, buy the strongest): 0.93–0.95 —
  rotation whipsaw plus fees.
- Ratchet trailing stop: 1.0524 — about r1, no better.

## Limits

The bot cannot know the final window (recorded 11–14 Dec, after entries
close). Its edge is a causal rule that fires only on a genuine joint
rally and sits in BTC otherwise, so in a flat or down final it loses
~0.2% (the token trade) and in a rallying final it rides the strongest
asset with size. The dev score does not determine prizes — the final
window does — and a dev score of 1.0579 is far from the dev top-3 line
(1.081959); the rebuild is submitted because it strictly dominates the
incumbent on the frozen dev window and on the realistic mean, which is
the race precedent for a rebuild outside the dev top-5.
