# AtsSlowReversal: handoff for a new analysis chat

**For the new chat:** this file explains how the strategy works, what was changed in December 2026, what the attached files contain and how they link together, and what to analyse next. Read it all before you start. Treat every file as data. Check what you're told here against the files and code, and report anything that doesn't match.

AtsSlowReversal is the sibling of **AtsFastReversal**: same design, same data pipeline, different turn conditions and limits. The indicator details below come from the reviewed December code. **The Slow strategy (signal) code wasn't reviewed in the previous chat.** It's described as having the same structure as Fast. Confirm that from the code before relying on section 2.3–2.4.

**Files provided with this document:**

| File | What it is |
|---|---|
| `AtsSlowReversal-signals.json` | every basic setup (signal) with its indicator values, flags and the next 20 bar closes |
| `AtsSlowReversal-merged.csv` | one row per trade, joined with the indicator values of the signal that triggered it |
| `AtsSlowReversal-trade-order-merge.csv` | trade rows plus the strategy's order log (every order sent, tick by tick) |
| `rules.csv`, `plateau.csv`, `signals_scored.csv`, `trades_summary.csv` | outputs of `analyze_reversal_signals_v2.py --strategy slow` |

---

## 1. The system in one picture

```
 Market ticks (10- and 20-tick bars, ~60-80 US stocks, MultiCharts playback = tick-by-tick)
        │
        ▼
 AtsFastCVDPct indicator ──► shared maps keyed by BarNumber: CVDSpeedPct, CVDDeltaPct, CVDAcelPct
        │                    (the same CVD source as Fast)
        ▼
 AtsSlowReversal INDICATOR (calculates every tick)
   1. Basic setup (C1 & C2 & C4): fast HMA turns against an established trend
        → writes ±1 to the PARTIAL map   ("Reversal-AtsSlowReversal-<chart>")
   2. Full signal (C6 & C13): CVD Speed and Delta confirm the turn
        → writes ±1 to the FULL map      ("AtsSlowReversal-<chart>")
   3. Logs every tick of the setup bar and the next 20 bars
        → C:\Invest\logs\ind\AtsSlowReversal-<Symbol>-<BarType>-<Interval>-...-<BarDate>-<RunStamp>.csv
          (one file per chart per trading day; rows are written once per bar)
        │
        ▼
 AtsSlowReversal STRATEGY (expected to mirror AtsFastReversal; verify)
   - reads the FULL map → entry; the PARTIAL map → reversal exit; the CVD maps → CVD exit
   - logs orders and trades → C:\Invest\logs\signal\*.csv
        │
        ▼
 Python tools (same as Fast)
   build_signals.py   indicator logs               → AtsSlowReversal-signals.json
   merge_trades.py    trade logs + indicator logs  → AtsSlowReversal-merged.csv
   (order merge)      trade logs + order logs      → AtsSlowReversal-trade-order-merge.csv
   analyze_reversal_signals_v2.py --strategy slow  → rules.csv, plateau.csv, signals_scored.csv, trades_summary.csv
```

The indicator and the strategy talk **only through the shared maps**, keyed by the `BarNumber` of the same chart, which is identified by symbol, bar type and bar interval.

---

## 2. How a trade is created: indicator → strategy

### 2.1 Indicator: when a setup is even considered (short shown; long is the mirror)

On each tick, the short setup block runs only if **all** of these hold:
- the fast HMA (7) has just turned down (`IsHMAFastTurnDn`), within `HMaxTurnBars = 2` bars;
- at the turn, **the fast HMA is already at or below the slow HMA (14)**. This is the "softer" turn that sets Slow apart from Fast;
- no short full signal in the last `HMinTrendBars = 7` bars, and no fast-HMA turn up in the last 7 bars;
- `BarsToday > TrendUpBarCount`;
- the time is before `SessionEnd − 100 + 15`, i.e. **15:15**.

### 2.2 Indicator: basic setup and gates

**Basic setup:**

| Flag | Test | Limit |
|---|---|---|
| C1 | `TrendBarCount >= HMinTrendBars` **and** the trend started today | 7 bars |
| C2 | `DeltaATRs >= HMinATRs` and `DeltaPips >= HMinDeltaPips` | 6 ATR, 30 pips |
| C4 | `Angle >= HMinAngleLim` | 19 |

When C1, C2 and C4 all hold: the indicator writes ±1 to the **partial map**, sets `BasicSetup = ±1`, and computes the gates below. In the log, `SignalSent` = the partial-map value (the basic setup), **not** the full signal. The values depend on `TrendBarCount`, so they're only meaningful on the signal bar. `AvgATR = AvgTrueRange(36)[1]`.

**Gates (short / long):**

| Flag | Short | Long | Status |
|---|---|---|---|
| **C6** Speed | `CVDSpeedPct <= −20` | `>= 20` | **required** |
| **C13** Delta | `CVDDeltaPct <= −10` | `>= 10` | **required**; short sign fixed in December |
| C10 Accel | `CountIf(CVDAcelPct <= −30, 2) > 0` | `>= 30` | logged; current **or** previous bar |
| C8 PipSpeed | `PipSpeed <= −0.50` | `>= 0.50` | logged; short side was `AbsValue` before December |
| C11 ATRsFromHma | 0.7 – 1.5 | 0.6 – 1.5 | logged |
| C5 Speed flip | PipSpeed ≥ 0.6 on one of the last 2 bars, now ≤ −0.6 | mirror | logged |
| C7 | `PipSpeedTrendPct <= 75` | same | logged |
| C9 | `HMAGapCV <= 0.9` and `HMAGapStdDev <= 0.50` | same, with the long limit | logged |
| C3, C12 | not calculated any more (the old pattern and CVD scores) | | always 0 in the log |

**Entry rule this run: `C6 And C13`, the same on both sides.** When it holds, the indicator writes ±1 to the **full map**, once per bar. Flags are reset at the **start** of each bar and C6/C10 are assigned on every tick, so a signal can fire on a later tick once the CVD values arrive. On tick 1 the CVD maps can be empty and read as 0. Zeros can't pass C6 or C13, so they only delay a signal.

### 2.3 Strategy: entry (expected to match Fast; confirm in the code)

1. While flat, read the full map for the current BarNumber. If there's an entry, record `SignalBar` and the direction.
2. Send a limit order at the signal close ± 1 pip, for up to `MaxBarsFromSignal` bars, only if price hasn't moved against the signal. Otherwise an `Entry,...,None` order row is logged.
3. Initial stop at `Close ∓ 1.5 × ATR(36)`. Size `NumUnits(Equity, 20)`.

### 2.4 Strategy: exits (expected to match Fast; confirm the levels)

| Phase | Stop | Profit taking |
|---|---|---|
| 1 Full position | tightens to the slow-HMA extreme / 1.5 ATR | 1/3 of the shares at +`ProfitATR0` ATR (limit); fail-to-move after N bars |
| 2 After the 1/3 exit | past breakeven, about +0.5 ATR | CVD exit when Accel flips; Prof_1 at about +3 ATR on the HMA cross |
| 3 Runner | HMA-based trailing stop | Prof_2 |
| Always | stop order resent every tick | session-end exit; reversal exit on the opposite partial-map setup |

**Strategy fixes made to Fast in December.** Check each one is also in Slow, and apply it if not:
- `TradedSignalBar`: block re-entry on the same signal after a stop-out.
- CVD exit with its own price variable (`CVDExitPrice`): before, a short CVD exit at a limit of 0 could never fill, and setting `ProfitPrice1` for the CVD exit could trigger Prof_1.
- `ProfitShares0` reset for each trade.
- Trade log only records this strategy's own entries (filter on `EntryName(1)`).

Also check the entry names (`LE_…` / `SE_…`). The analysis treats `EntryName` starting with `L` as long.

---

## 3. The files and how to use them

### 3.1 `AtsSlowReversal-signals.json`: the main dataset

Built by `build_signals.py` from the indicator logs. Each day's files are merged automatically: rows are grouped by symbol, date **and interval**. Structure:

```json
{ "meta": { "strategy": "AtsSlowReversal", "horizon_bars": 20, "signals", "complete_signals",
            "symbols", "dates", "notes", "build_stats": {...} },
  "signals": [ {
      "id": "ADBE-20261105-15166-20-S",           // symbol-date-bar-interval-side
      "symbol", "date", "time", "bar", "interval",
      "direction": "long|short", "signal": 1|-1,   // basic-setup direction
      "tick_first", "tick_last", "values_tick", "values_row_was_shifted",
      "entry_close",                              // close on the FIRST tick of the signal bar
      "atr",                                      // indicator AvgATR on the signal bar
      "indicators": { CVDSpeedPct, CVDDeltaPct, CVDAcelPct, CVDAcelPct_1, PipSpeed, ATRsFromHma,
                      ATRsFromSlowHma, DeltaATRs, TrendBarCount, Angle, DeltaPips, PipSpeedTrendPct,
                      HMAGapStdDev, HMAGapMean, HMAGapCV, AvgATR, ... },
      "flags": { "C1", "C2", "C4", "C6", "C7", "C8", "C9", "C10", "C11", "C13", ... },
      "fwd_close": [c1 ... c20], "fwd_ret_atr": [r1 ... r20],
      "mfe_atr", "mae_atr", "bars_available", "complete" } ] }
```

- **One record per basic setup**, including setups that never passed C6 & C13. That's the baseline every filter is compared against.
- Indicator values and flags come from the **last row of the signal bar that still shows the setup** (`values_tick`). `entry_close` comes from the first tick.
- Forward closes come from the same symbol, date and interval. A missing bar is `null`, giving `complete = false`. A signal late in the day loses its forward bars at the close, so it ends up incomplete.

#### The normalized return r_k

$$
r_k \;=\; \text{sg}\cdot\frac{\text{close}_{k}-\text{entry\_close}}{\text{ATR}}, \qquad k=1,\dots,20,\qquad \text{sg}=\begin{cases}+1 & \text{long}\\-1 & \text{short}\end{cases}
$$

**r_k is the gain in the trade's direction k bars after the signal, measured in ATRs.** For example, r_5 = +1.2 means that 5 bars later price was 1.2 ATR in the trade's favour.

Why it's built this way:
- **Dividing by ATR** makes results comparable across stocks and volatility, and matches the strategy's stops and targets, which are set in ATR.
- **Multiplying by sg** puts longs and shorts on one scale: positive is always good.
- **No exit logic.** r_k measures the **entry signal** alone, so entries and exits can be judged separately.

Measures built from r_1 … r_20:

| Measure | Definition | Used for |
|---|---|---|
| `mfe20` / `mae20` | max / min of r_k | how far it went for and against |
| `oracle` | best r_k before any r_k <= −1.5 (initial stop) | the most a perfect exit could make, i.e. the ceiling for exits |
| `stopped` | any r_k <= −1.5 within 20 bars | stop-out rate |
| `sim` | first r_k >= +2 gives +2; first r_k <= −1.5 gives −1.5; otherwise r_20 | a simple, realistic result to check against |
| `adj10` | r_10 minus that day's average move | removes the market's direction that day |

**Limitations:** closes only (no intrabar highs or lows), and r_k starts from the signal-bar close, not the actual fill. Check that `signal` is only ±1, and recompute r_k from `fwd_close` if in doubt.

### 3.2 `AtsSlowReversal-merged.csv`: trades with their signal values

Built by `merge_trades.py`. One row per **position**: trade columns (`Symbol, EntryDate, EntryTime, EntryName, EntryPrice, ExitDate, ExitTime, ExitName, ExitPrice, Shares, Profit/Loss, BarNumber, SignalBar, R/T`) followed by `ind_*` columns.

- `ind_*` is the indicator row of the signal bar. The match is on symbol, date, **interval** (from the file name) and `SignalBar`, taking the last row where `BasicSetup` equals the trade's direction.
- Result in ATR units: `R = Profit/Loss / (Shares × ind_AvgATR)`.
- **To link to the JSON:** `Symbol = symbol`, `EntryDate` (as `YYYYMMDD`) `= date`, `SignalBar = bar`, `ind_Interval = interval`, side `= direction`.
- `ExitName` and `Profit/Loss` cover the whole position, and `ExitName` is only the **last** exit. Partial exits are hidden.
- Trades with no matching signal go to `AtsSlowReversal-missing-signal.csv`.

### 3.3 `AtsSlowReversal-trade-order-merge.csv`: what the strategy did, tick by tick

This file is a concatenation of two layouts, and **its header doesn't describe its rows**. Parse each row by its number of non-empty fields:

| Fields | Row type | Columns |
|---|---|---|
| 14 | trade | as in the merged CSV above |
| 23 | order | `R/T, Shares, Purpose, Type, Name, Market, Limit, Stop, BarDate, BarTime, Close, TickCount, BarNumber, SignalBar, BarsInTrade, ExitRevSignal, EntrySignal, CVDDeltaPct, CVDSpeedPct, CVDAcelPct, PipSpeed, ATRsFromHma, computertime` |

- Order rows have **no symbol**. Link them to trades by `BarDate`, `SignalBar` and the time window between entry and exit. Check how many trades actually link; in the Fast December file it was only 5.
- What the order rows show:
  - `Entry ... None`: skipped entries.
  - Stop-loss rows written every tick: the stop price path.
  - `Prof_0`, `Prof_1` and `Prof_2` rows: target prices.
  - CVD-exit rows: the CVD exit and its limit price.
  - The CVD columns are the **strategy's** reading at that tick.
- **Use it for:** rebuilding how the stop tightened, when the 1/3 exit happened, how many entries were skipped, and whether each exit order behaved as designed.

### 3.4 Outputs of `analyze_reversal_signals_v2.py --strategy slow`

| File | Contents | Use it to |
|---|---|---|
| `rules.csv` | for each rule, side and period (train / test / all): `n, per_day, mfe, mae, oracle (+CI), stop_rate, sim (+CI), adj10` | compare filters against the **"All setups"** baseline; trust only what holds on **test** |
| `plateau.csv` | oracle and sim on the grid `Dl >= {–,0,10,20,30}` × `S >= {–,0,10,20,30,40}` | check a limit sits on a broad plateau, not a lone peak |
| `signals_scored.csv` | one row per signal: indicators, flags, aligned `S, Dl, A0, A1, M, P`, `mfe20, mae20, oracle, sim, stopped, adj10, adj20, split` | custom analysis (Slow-specific gates C5, C7, C9, C11, time of day), and joining to trades |
| `trades_summary.csv` | for each side: `n, net, avg, win, avgR, R_lo, R_hi` | headline trade result |

Notes:
- CIs are a bootstrap that resamples whole days. The flag checks are printed to the console only.
- `LIMITS['slow']` in the script (`pip 0.5, hmin_long 0.6, hmin_short 0.7, hmax 1.5, accel 30, delta 10`) still rebuilds the **old** Slow rule, `C8 & C11 & C10 & C13`, in the "Current rule" row, and tests C8 as `|PipSpeed|`. For this run, add a `C6 & C13` rule with Speed 20, and an aligned C8.
- The trade summary counts every row in the merged file, so check for re-entries and other strategies' entries.

---

## 4. What's known from before (treat with caution)

From the earlier analysis (Sep–Nov 2026, 2,710 Slow setups), **before** the December fixes:
- **Same direction as Fast, but weaker.** Delta and Speed improve on the baseline; a random setup has no edge.
- **Longs:** C11 and C10 *did* add value on top of Delta in both periods. The rule `C8 & C11 & C10 & C13` (with C13 fixed) gave a fixed-exit result of +0.47 on train and +0.58 on test (test CI +0.15 to +1.00, **n = 49**).
- **Shorts:** weak on test, and C11 hurt shorts.

**Why these may not hold:**
- They were produced by the old pipeline, which mixed 10- and 20-tick bars, took tick-1 values, and in Fast's case accepted rows that weren't ±1.
- The older Slow indicator logged only full signals, once, on the tick they fired, and had several bugs:
  - short C13 not mirrored;
  - short C8 used `AbsValue`;
  - the entry rule differed by side (longs `(C3 Or C12) And C8`, shorts `(C3 And C12) And C8`);
  - the reset ran at the end of the bar, which disabled the repeat-signal guard;
  - C6 and C10 could carry values from an earlier tick.

Treat the new run as the first clean Slow dataset.

---

## 5. Next steps for the new chat

**Step 0: check the data first.**

| Check | Expected |
|---|---|
| `signal` values in the JSON | only ±1 |
| `meta.build_stats`: shifted files / unshifted rows | 0 |
| C6 against aligned Speed ≥ 20; C13 against aligned Delta ≥ 10; C8 against aligned PipSpeed ≥ 0.5, **both sides** | agreement exactly 1.000 |
| C11 against 0.6/0.7 ≤ ATRsFromHma ≤ 1.5 by side | 1.000 |
| r_k rebuilt from `fwd_close` against the stored values | no mismatches |
| median `mfe20` | a few ATR, not tens |
| share of signals with Speed = Delta = 0 at `values_tick` | small |
| signals per symbol-day: basic setups, and setups logged on several ticks | sensible (logging is now every tick) |
| repeated (Symbol, SignalBar, interval) in the trades | none |
| `EntryName` values | only Slow's own entries |
| exit types, long against short | no unexplained asymmetry (CVD exits on both sides) |
| full signals (C6 & C13) against trades plus skipped entries | they should account for each other |

**Step 1: trade results.** Net, win rate, average R by side, exit breakdown, day-clustered CIs. Aim for at least 150–200 trades per side; Slow trades less often than Fast, so expect fewer.

**Step 2: link trades to signals.** For the same signals, realized R against `sim` and `oracle`. The gap measures what the exits cost or gain.

**Step 3: entry filters, signal level and post-hoc on trades.**
- Speed ≥ 20 / 30, Delta ≥ 10 / 20.
- On top of `C6 & C13`, re-test what helped Slow before: **C11 and C10 for longs**, C11 for shorts (which hurt before).
- Slow-specific gates: C5, C7, C9, C8 (now aligned).
- Check `plateau.csv`, and keep only filters that improve on the baseline on **both** train and test.

**Step 4: exits.** Use r_1 … r_20 for alternative exits, and the order rows for what the real stop did:
- stop-tightening delay in phase 1;
- the first-target level and size (1/3 against 1/2);
- time to peak (bars 1–5 against 10+);
- the breakeven stop after the first exit;
- the CVD-exit threshold.

**Step 5: compare with Fast.** Same CVD source and pipeline, so put the baselines, filter lifts and exit gaps side by side. Note which findings are shared and which are Slow-only.

**Step 6: report** each finding with its sample size, CI and train/test result, and say plainly when a result is too small or too noisy to act on.

---

## 6. Known limits and open items

- **Strategy code not reviewed.** Confirm the entry and exit logic, and the December fixes, in the Slow strategy before analysing exits.
- **Closes only** in the JSON. `fwd_high` / `fwd_low` would make MFE, MAE, oracle and the stop simulation exact.
- **The trade log records only the final exit.** Partial exits only appear in the order rows.
- **The reversal exit can fire on a stale setup.** The partial map isn't cleared within a bar, so the reversal exit can fire on a setup that vanished before the bar closed.
- **Two ATRs.** `R` uses the indicator's `AvgATR`; the strategy uses `ATR(36)`.
- **Logging details:**
  - Files are now **one per chart per trading day**, written once per bar, named `...-<BarDate>-<RunStamp>.csv`.
  - A re-run gets a new RunStamp. Don't mix two runs of the same dates when building the JSON: the builder would drop the second copy of each signal as a duplicate.
  - If "can't write to file" errors appeared during the run, some rows may be missing. Look for gaps (`complete = false`, `bars_available` < 20 in mid-day).
- **Multiple testing.** Prefer plateaus to single best points, and keep a period of data never used to choose anything.
- **Scripts.** `build_signals.py`, `merge_trades.py` and `analyze_reversal_signals_v2.py` (with its guide, `analyze_reversal_signals_v2.md`) can be provided on request, along with the Slow indicator code (`AtsSlowReversal.ind.txt`).
