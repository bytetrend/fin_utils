# AtsTrendAcceleration: briefing for a new analysis chat

Read this first. It explains how the strategy works, what the three data files contain, how `r_k` is defined, what has already been found, and what to do next. Everything marked **verified** was checked against data in earlier chats. Everything marked **unverified** is an assumption.

---

## 1. What the strategy is

AtsTrendAcceleration is a momentum entry strategy for MultiCharts (PowerLanguage / EasyLanguage), trading US stocks on 10-tick and 20-tick bars. It looks for a bar that is moving fast, with order flow (cumulative volume delta, CVD) agreeing, and with price stretched away from the slow Hull moving average (HMA). It enters in the direction of the move with a limit order on the next bar.

There are two programs that talk to each other:

| Piece | File | Job |
|---|---|---|
| Indicator | AtsTrendAcceleration indicator (code not seen in earlier chats) | Evaluates the entry conditions on every tick. Writes a signal (+1 / -1) into a shared in-memory map keyed by bar number. Also writes a "partial setup" map used as a reversal exit. Logs signal rows to a CSV. |
| Strategy | `AtsTrendAcceleration.signal.txt` (the fixed copy is `AtsTrendAcceleration.signal.fixed.txt`) | Reads the signal from the map, places the entry order, manages stops, targets and exits, and writes order / trade logs. |

The two share data through `MapNN.Share` (maps) with names built from the system name and chart name (`symbol-barType-interval`). The CVD values (`CVDDeltaPct`, `CVDSpeedPct`, `CVDAcelPct`) come from a third indicator (`AtsFastCVDPct`) through shared maps and are read with `MapNN.Get(id, BarNumber)`.

---

## 2. How the indicator and the strategy create a trade

### Step 1: the indicator decides there is a signal

Conditions as written for the **short** side. The long side mirrors them with positive values and `>=`. These were pasted by the user and are the current limits.

```
ATRsFromSlowHma = Round(IFF(AvgATR>0,(HMASlowValue - High)/AvgATR,0),DecP);
C2 = ATRsFromSlowHma <= MaxATRsFromHma;          // 2.0
C3 = ATRsFromSlowHma >= MinATRsFromHma;          // 1.3
C5 = TrueRange >= AvgATR * TrueRangeFactor;      // 1.2  (computed, NOT used in the If below)
TwoBarTrueRangeVal = AtsTrueRange2Bar;
C7 = TwoBarTrueRangeVal >= AvgATR * TwoBarTrueRangeFactor;   // 2
If C2 And C3 And C7 Then Begin
   C8  = PipSpeed <= -1 * PipSpeedLimit;         // 0.6
   C6  = CVDSpeedPct <= -1 * CVDSpeedPctLim;     // 30
   C9  = CVDAcelPct <= -1 * CVDAcelPctLim or CVDAcelPct[1] <= -1 * CVDAcelPctLim;  // 40
   C13 = CVDDeltaPct <= -1 * CVDDeltaPctLim;     // 10
   BasicSetup = -1;
   If C8 And (C6 or C9) and C13 Then Begin SignalSent = -1;
```

In words, a short signal needs all of:
- Price is 1.3 to 2.0 ATR **below** the slow HMA (`MinATRsFromHma` to `MaxATRsFromHma`).
- The two-bar true range is at least 2 x the average ATR (`C7`).
- Pip speed is at most -0.6.
- CVD delta is at most -10 %, **and** (CVD speed is at most -30 % **or** CVD acceleration is at most -40 %, on this bar or the previous one).

Known quirk: `C5` (`TrueRangeFactor`) is computed but never used, so that limit currently does nothing.

Values of the current limits: PipSpeedLimit 0.6, TrueRangeFactor 1.2 (inert), TwoBarTrueRangeFactor 2, MinATRsFromHma 1.3, MaxATRsFromHma 2, CVDDeltaPctLim 10, CVDSpeedPctLim 30, CVDAcelPctLim 40.

### Step 2: the strategy reads it and sends an entry

- On the signal bar the strategy reads `MapNN.Get(FullSignalMapId, BarNumber)`: +1 long, -1 short. It records `SignalBar` and sets `EntryLimitPrice = Close +/- EntryPipLimit * OnePip` and `EntryStopPrice = Close -/+ 1 pip`.
- If the signal is still alive (`BarNumber - SignalBar <= MaxBarsFromSignal`, currently 1) and the strategy is flat, it sends `Buy` / `SellShort` **Next Bar at EntryLimitPrice Limit**. Share count comes from `NumUnits(Equity, 20)` (Equity = 20,000).
- Entries are blocked in the last 45 minutes of the session.
- The initial stop is `StopLossPrice = HMASlowValue` (the slow HMA value at entry). Because the entry filter keeps price 1.3 to 2.0 ATR from that HMA, the initial stop sits about 1.3 to 2 ATR away.

**Verified:** only about 17 % of signals become trades. The entry is a one-bar limit that only fills if the next bar opens within about a pip of the signal close. The signals that do fill drift worse afterwards than the ones that don't (see section 7).

### Step 3: order management after the fill (three stages, by remaining share count)

| Stage | When | Stop | Other exits |
|---|---|---|---|
| 1 | `EntryShares = CurrentContracts` (full position) | `MaxList(StopLossPrice, HMAFast[3])` for longs (mirror for shorts). Ratchets toward price. Plain stop order; the `StopLimitPrice` is only logged. | `Prof_0` limit sells **1/3** of the shares at entry/close +/- 2 ATR (`ProfitATR0 = 2`). |
| 2 | `CurrentContracts = EntryShares - ProfitShares0` (after the first third has been sold) | At least entry +/- 0.5 ATR, also `HMASlow[1]` -/+ 1.5 ATR, `Close` -/+ 1.5 ATR | `CVD_1` market exit if CVD acceleration and speed both turn against (30 / 30). `Prof_1` limit for half the rest, only if the HMAs have crossed the other way and price is 3 ATR in profit. |
| 3 | Anything else | `HMAFast` -/+ 1.5 ATR, `HMASlow` extreme over 10 bars | `Prof_2` limit |

Exits common to all stages: `LX_1530` / `SX_1530` market exit near the session end, `LX_Reversal` / `SX_Reversal` market exit when the indicator's partial-setup map shows the opposite setup.

**Verified from the order data:**
- The profit target does fill. It only sells 1/3 of the position, so the trade's last exit is usually still the stop. The order log prints the full share count on this order, which hides that.
- Trades that reached stage 2 (target filled): 307 of 1,163, 99 % winners, +$3,586. Trades that never reached the target: 856, 18 % winners, -$4,661. Total -$1,075.
- Breakeven hit rate with the current payoff is about 32 %. The strategy is at 26 %.

### Step 4: logging

The strategy appends to `...-orders.csv` (every order, every tick), `...-signals.csv` (signal rows) and `...-trades.csv` (one row per closed trade, final exit only). The indicator writes its own log. A Python builder turns the indicator and signal logs into `AtsTrendAcceleration-signals.json`, and a merge script builds the two CSV files below.

---

## 3. Fixes already made to the strategy file

Taken from an audit checklist written for the sister strategy AtsFastReversal. Applied in `AtsTrendAcceleration.signal.fixed.txt` (not yet compiled or run live at the time of writing):

1. **C1, re-entry on the same signal after a stop-out.** Added `TradedSignalBar` and `And SignalBar <> TradedSignalBar` on the entry. Evidence: 16 extra trades on a repeated symbol, date and signal bar, -$70.
2. **C4, `ProfitShares0` never reset.** Now set to 0 at entry. Evidence: in 140 of 307 partial-fill trades the sold size did not equal one third of the shares. This can push a trade into the wrong stage.
3. **C5, other strategies' trades in the trade log.** Trade log now filters on `EntryName(1)`. Evidence: 5 FastRev / SlowRev rows in the merged file.

**Not yet checked (code never provided):** the indicator (A1 to A5, B1) and the Python tools `build_signals.py` and `merge_trades.py` (D1 to E2). The checklist items most likely to apply:
- A1, short side conditions not mirrored (check every direction-dependent flag against its logged value).
- A2, limits in the code not the intended ones.
- A4, CVD inputs reading as 0 on the first tick of a bar.
- B1, different log statements writing different column layouts (shifted columns).
- D2 / E1, grouping or matching by symbol and date without the chart interval; indicator values taken from tick 1 instead of the last tick of the signal bar.

**Data from before the fixes** contains the C1, C4 and C5 problems. Do not mix pre-fix and post-fix trades without flagging it.

Other small things left alone: the short Prof_1 order is named `SX_Prof1` but logged `SX_Prof_1`; the logged `Limit` on stop orders is not a real order; `FailToMove` is commented out here.

---

## 4. The three data files

### 4.1 `AtsTrendAcceleration-signals.json`: every signal, with prices after it

Use this to measure what price does after a signal, independent of whether a trade happened. This is the main tool for judging entry parameters.

Current version at the time of writing: 6,780 signals, 6,772 with a complete 20-bar forward path, 131 source files, 60 symbols, 50 trading dates (2026-09-01 to 2026-12-15).

Per signal fields:
- `id`, `symbol`, `date`, `time`, `bar` (bar number), `direction` (+1 / -1), `tick_first`, `tick_last` (first and last tick of the signal bar where the signal showed), `interval` (10 or 20 ticks)
- `entry_close`: reference price for returns
- `atr`: the ATR at the signal
- `indicators`: `CVDSpeedPct`, `CVDDeltaPct`, `CVDAcelPct`, `CVDAcelPct_1`, `AvgATR`, `BarATR`, `PipSpeed`, `ATRsFromHma`
- `flags`: C1 to C13 as logged
- `fwd_close[20]`: close of each of the next 20 bars
- `fwd_ret_atr[20]`: the normalized return `r_k` (section 5)
- `mfe_atr`, `mae_atr`: best and worst excursion over the 20 bars, in ATR
- Not included: the two-bar true range and `BarATR_1`. So `TwoBarTrueRangeFactor` cannot be tested from this file.

### 4.2 `AtsTrendAcceleration-merged.csv`: one row per executed trade, with indicator values

One row per real trade (the signals that actually filled). Includes trade fields (symbol, entry / exit date and time, entry and exit names, prices, shares, P/L, signal bar) and the indicator values at the signal (`ind_*` columns, for example `ind_Close`). Use it to:
- see realized P/L by direction, time of day, symbol, exit type;
- relate indicator values to the realized result;
- check that the traded signals are within the current limits.

Two versions existed: an older one (180 trades, Nov 9 to 13, a different config) and a newer one (117 trades, Sep 1 to Nov 12, all within current limits). Always check which one you were given, and the date range and trade count, before reading anything into it. Note it records the final exit only, not partial exits.

### 4.3 `AtsTrendAcceleration-trade-order-merge.csv`: each trade, with every order row

The same trades, expanded with the full order log. 135,231 data rows and 175 header fields in the version used so far. Layout:
- 14 trade columns, filled only on the first row of each trade (forward-fill by trade when reading).
- 23 order columns: `order_R/T`, `order_Shares`, `order_Purpose` (Entry / Exit / blank), `order_Type`, `order_Name` (for example `LX_StpLoss`, `SX_Prof_0`, `LX_CVD_1`), `order_Market`, `order_Limit`, `order_Stop`, `order_BarDate`, `order_BarTime`, `order_Close`, `order_TickCount`, `order_BarNumber`, `order_SignalBar`, `order_BarsInTrade`, `order_ExitRevSignal`, `order_EntrySignal`, `order_CVDDeltaPct`, `order_CVDSpeedPct`, `order_CVDAcelPct`, `order_PipSpeed`, `order_ATRsFromHma`, `order_computertime`.
- About 138 further columns with junk header names (`order_1`, `order_100` ...) that are entirely empty. Ignore them.

Use it to study order management: stop and target distances, MFE / MAE, how the stop ratchets, which exit fired, partial fills, and tick paths while in the trade. Each order row is logged on every tick while the order is live, so one trade has many rows; the logged `order_Close` gives a tick path until exit only.

Caveats found:
- The `order_Shares` of `Prof_0` is the full position, but the real order is 1/3.
- The "Limit" of `StpLoss` is not a real order (the strategy sends a plain stop).
- The path ends at exit, so any test of wider stops needs the signals file's forward closes (coarse).
- Per-trade metrics are built from `Entry` rows, so `order_*` indicator values on the first Entry row are the trigger-tick values, without the later-tick drift.
- The file mixes in a few FastRev / SlowRev trades; filter on entry name `LE_TrendAcel` / `SE_TrendAcel`.

### 4.4 How the three files fit together

| Question | File |
|---|---|
| Is there an edge in the signal itself, before orders? | signals.json |
| Which entry thresholds are good? | signals.json (test and train split), cross-checked on merged.csv |
| What did the traded subset earn, and why? | merged.csv |
| Are stops, targets and exits sensible? | trade-order-merge.csv |
| Why do only about 17 % of signals fill, and is the fill biased? | signals.json joined to trades on (symbol, date, signal bar) |
| Are the logs trustworthy? | all three, using the checks in section 8 |

Join key between files: `(symbol, date, interval, signal bar)`. **Always include the interval** (10 vs 20 ticks). In the data used so far, the trade-order file matched all 1,163 trades to a signal record on symbol, date and signal bar; the merged.csv to signals.json join was partial (37 of 117) because tick fields did not align.

---

## 5. What `r_k` is and why the signals file exists

`r_k` is the **normalized forward return of a signal, k bars after it fired**:

```
r_k = direction * (close[k] - entry_close) / AvgATR          k = 1 ... 20
```

- `direction` is +1 for a long signal and -1 for a short, so a positive `r_k` always means the move went the way the signal said, whatever the side.
- `close[k]` is the close of the k-th bar after the signal bar (`fwd_close[k]`).
- Dividing by `AvgATR` makes results comparable across a $20 stock and a $400 stock, and across 10- and 20-tick bars. An `r_k` of 0.2 means price moved 0.2 ATR in your favor.
- A basis-point version is also useful: `b_k = direction * (close[k] - entry_close) / entry_close * 10000`. Median ATR is about 2.6 bp of price, so one ATR is only a few basis points. Use bps whenever converting to money.
- Per-signal summaries: average of bars 1 to 10, `mfe_atr` and `mae_atr` (best and worst excursion within 20 bars).

**Why it exists.** The trade log can't judge the entry rules for two reasons: only about 17 % of signals fill, and the result of a trade is mixed with the effect of stops and targets. `r_k` removes both: it uses **every** signal and a fixed horizon. So it answers: "if the signal fires, where is price k bars later?" It is a measure of the signal's edge, independent of order management.

**What `r_k` is not.** It is the return of the signal, not of an executed trade. An executed trade enters later (limit fill), exits by stops and targets, and pays costs. So signal edge does not translate directly into trade P/L.

**How to analyze it correctly**
1. Compute the per-signal outcome as a **winsorized** average of bars 1 to 10 (clip at the 1st / 99th percentile).
2. Signals cluster in time (many signals per symbol-day, and market-wide moves). Do not treat them as independent. Use a **cluster bootstrap by date** (50 dates) for confidence intervals.
3. For any threshold you test, use a **chronological train / test split** (train = earlier dates). Reject anything that only works in one half.
4. Remember the multiple-comparison problem: about 60 threshold looks per sweep. A single "best" threshold is not evidence.
5. Keep the base set to signals that pass the current limits at their logged values, and note the logging-drift problem (section 7).

---

## 6. Findings so far

All numbers are from the data available through Dec 15, 2026.

**Signal edge (signals.json, 6,772 complete signals)**
- Average forward return about +1.0 bp (95 % CI +0.7 to +1.4), roughly 0.2 ATR. Flat across bars 1 to 10, fading by bar 20. Longs hold about +1.0 bp at bar 20; shorts fade to +0.3 bp and are not significant.
- Current limits mostly sit in the right places. PipSpeed: signals under the limit are -0.4 bp, above about +1.0 bp. CVD speed / acceleration: raising them changes nothing. Min / Max ATRs from HMA: no independent relationship.
- The one candidate: a true-range filter (`C5`, `TrueRangeFactor`). TR >= 1.2 gives +1.51 bp vs +1.02 baseline (53 % of signals kept; train 0.75 to 1.20, test 1.41 to 1.96). Raising CVD delta to 20 looks like a gain but disappears once TR >= 1.2 is applied.
- **But this is unreliable** because of look-ahead: indicator values in the signals file are logged at a later tick than the trigger tick, so signals that last longer inside a bar look better (mean return by signal duration in ticks: 0 ticks -0.03 bp, 1 to 2 ticks -0.21 bp, 3 to 5 ticks +0.58 bp, 6 to 9 ticks +1.39 bp, 10 or more ticks +2.51 bp). Single-tick signals have no edge. Part of the true-range filter effect is post-trigger information.
- Rough regression (R-squared 0.025, date-clustered errors): the bar-range ratio and PipSpeed matter, cheaper stocks do better, 20-tick bars beat 10-tick bars (+1.7 vs +0.9 bp).

**Traded signals (the 17 % that filled)**
- 1,147 of 6,772 signals filled. Traded signals drifted -0.16 bp afterwards, untraded signals +1.08 bp; the gap is -1.23 bp (CI -1.69 to -0.88). Consistent with the entry limit filling mostly when price fails to run away. Not caused by overlapping positions (only 11 blocked).
- Fill rate: 17 % for the first signal of a run versus 1 % for later ones.
- Realized slippage versus the signal-tick close is about 0 bp.

**Trades (1,163 with order data, Sep 1 to Dec 15)**
- Total -$1,075, 39 % winners, profit factor 0.80, average -0.63 bp per trade. Longs -$171, shorts -$905. September -$285, October -$454, November -$329.
- 97 % of trades end on the stop. The target (1/3 of the position) fills in 26 % of trades and those are 99 % winners (+$3,586); the remaining 74 % lose about $5.44 each (-$4,661).
- Changing the first-target size from 1/3 to 50 % changes almost nothing (-$11), because the remaining shares earn about the target distance on average (estimate assumes a clean one third; part of it was affected by the `ProfitShares0` bug).
- A replay of tighter trailing stops suggested +$200 to +$1,200, but the replay used a distance-based trail, not the real HMA stop, so treat it as direction only.

**Earlier work that should not be repeated**
- Optuna and parameter-optimizer output rule sets overfit; held-out tests failed. Random-forest AUC about 0.6.
- The first version of signals.json (4,258 signals) had no usable forward data and was discarded.
- Fixed 1:1 stop / target geometry loses at hit rates of 27 to 37 %.

---

## 7. Known data problems and traps

1. **Logging tick drift.** Indicator values in signals.json are from a later tick than the one that triggered. About 12 % of signals look outside the current limits at their logged values purely because of drift. This means looser limits cannot be tested from this file. The fix is a re-export with indicator values and price **at the exact trigger tick**, forward prices from that tick, and the two-bar true range. This request is still outstanding.
2. **`entry_close` anchor is ambiguous.** It matches the trade CSV's `ind_Close` only about 57 % of the time.
3. **Duplicate chart intervals.** 10- and 20-tick charts reuse bar numbers. Never group by symbol and date without the interval.
4. **Zero inputs on tick 1.** CVD values can read 0 on the first tick of a bar. Check how many signals have all-zero inputs.
5. **Final exit only** in the trade log, so partial exits are invisible there.
6. **Fix timing.** The C1 / C4 / C5 fixes changed behavior from the day they go live; earlier trades have the bugs.

---

## 8. Checks to run first on every new set of files

| Check | Expected |
|---|---|
| Values of `direction` in signals.json | only +1 and -1 |
| Stored `fwd_ret_atr[k]` vs rebuilt `direction*(fwd_close[k]-entry_close)/atr` | 0 mismatches |
| Median `mfe_atr` over 20 bars | a few ATR, not tens |
| Share of signals with all-zero indicator inputs | small, and broken down by tick |
| Each flag (C2, C3, C6, C8, C9, C13) vs its threshold, by side | agreement of 1.000 |
| Chain test: `X_1` of bar n equals `X` of bar n-1 | holds |
| Repeated (symbol, date, interval, signal bar) in trades | none (after the C1 fix) |
| Exit types, long vs short | no unexplained asymmetry |
| Trades with entry names from other strategies | none (after the C5 fix) |
| Partial fill size vs round(shares / 3) | equal (after the C4 fix) |
| Indicator values in the trade files vs signals.json for the same signal | identical |

---

## 9. Next steps, in order

1. **Re-validate the data after the fixes.** Once new logs exist from the fixed strategy, run the section 8 checks. Compare the trade count, repeated-signal count, partial-fill sizes and exit mix with the numbers above. Keep pre-fix and post-fix trades separate.
2. **Get the missing code and the trigger-tick export.** Ask for the indicator code, `build_signals.py` and `merge_trades.py`, and check the A1 to A5, B1, D1 to E2 items. Re-export signals with values and prices at the trigger tick, forward closes from that tick, and the two-bar true range.
3. **Decide whether `TrueRangeFactor` should be wired in.** With trigger-tick data, test `C5 = TrueRange >= AvgATR * factor` at 1.2 to 1.5 using the train / test split and cluster bootstrap. Paper trade before going live. If the effect disappears once measured at the trigger tick, drop it.
4. **Fix the entry.** The biggest measured leak is the 17 % fill rate with adverse selection. Test, on paper, a market entry or a limit about 3 pips from the close, against the current limit. Compare the average drift of what fills.
5. **Test the stop and target geometry.** The stop is the slow HMA, 1.3 to 2 ATR away, and the target is 2 ATR (about 1:1). Try an initial stop capped near 1 to 1.25 ATR, or a stop based on the fast HMA, and a nearer first target (`ProfitATR0` around 1.5). These need a strategy rerun or an event-level simulator that applies the real HMA stop; the tick paths in the order file are only valid for tighter stops and nearer targets.
6. **Look at the shorts.** Shorts lost -$905 against -$171 for longs, and the signal-level edge for shorts fades by bar 20. Check whether shorts should be restricted or filtered.
7. **Look at the segments the earlier sweeps hinted at (do not act on them without out-of-sample proof).** 20-tick bars, cheaper stocks, the first hour of the session, ATR below 1.5 bp of price (weak).
8. **Only then re-run the full optimization**, using the train / test split, date-clustered CIs and a pre-registered short list of candidates.

---

## 10. How to work in the new chat

- Start by asking the user for the three files, the strategy file, and the indicator and Python tool code if available. Say which version of each file you got (date range, number of signals or trades).
- Environment notes from earlier sessions: no statsmodels (implement OLS with clustered errors in numpy), run Python with `python3 -I`, no internet from the shell.
- Report each audit item as found, not found, or can't tell, with the reason.
- Lead with the bottom line. Say plainly when a result is not robust. Prefer the signal-level analysis (`r_k`) for entry questions and the order-level analysis for exits, and don't claim signal edge as trade profit.
- Be careful with any single "best" parameter; the dataset is only 50 dates and 131 files.
