# AtsSlowReversal: handoff for a new analysis chat (v3, 2026-12-20)

**For the new chat:** this file replaces the earlier AtsSlowReversal handoff and the Reversal handoff summary. It explains how the strategy works now, what was changed in the code in December 2026 (mostly logging and data capture), which files each run produces, how the Python tools turn those files into analysis outputs, and what to analyse next. Treat every file you are given as data. Check what this document says against the files and the code, and report anything that doesn't match.

**What changed since the previous handoff, in one paragraph.** The indicator now logs the real full signal (it used to log the basic setup under the name `SignalSent`), marks missing CVD values as missing instead of 0, writes a separate row on the exact tick a signal fires, and writes its thresholds to a params file. The strategy now also accepts a signal posted on the previous bar, and it writes extra trade columns (initial stop, partial-exit info), a legs log (one row per exit), symbol columns in its signals log, and its own params file. The high-volume logs are buffered and written once per bar. `analyze_reversal_signals.py` (v3) now reads the indicator logs directly, so the JSON builder is no longer needed for this strategy. `merge_trade_and_orders.py` (v2) fixes the order merge. **None of the December changes had been compiled and replayed when this was written. The first new run is also the first test of the code.**

---

## 1. The system

```
 Market ticks (10- and 20-tick bars, ~60-80 US stocks, MultiCharts Data Playback = tick by tick)
        |
        v
 AtsFastCVDPct indicator --> shared maps keyed by BarNumber: CVDSpeedPct, CVDDeltaPct, CVDAcelPct
        |                    (written by a separate study; can arrive late, see section 6)
        v
 AtsSlowReversal INDICATOR (every tick)
   1. basic setup (C1 & C2 & C4)  -> writes +/-1 to the PARTIAL map  "Reversal-AtsSlowReversal-<chart>"
   2. full signal  (C6 & C13)     -> writes +/-1 to the FULL map     "AtsSlowReversal-<chart>"
   3. logs  -> C:\Invest\logs\ind\   main log, -trigger.csv; one shared AtsSlowReversal-ind-params.csv
        |
        v
 AtsSlowReversal STRATEGY (IntrabarOrderGeneration = True; all logic only when RealTime)
   reads FULL map -> entry; PARTIAL map -> reversal exit; CVD maps -> CVD exit
   logs   -> C:\Invest\logs\signal\  orders, trades, signals, legs; one shared AtsSlowReversal-signal-params.csv
        |
        v
 Python: merge_trade_and_orders.py (v2), analyze_reversal_signals.py (v3)
```

`<chart>` = `Symbol-BarType-BarInterval`. 10-tick and 20-tick charts of the same symbol have separate BarNumber sequences, so **every join must include the interval**.

The strategy only runs in real time or Data Playback (`If RealTime`). A normal historical backtest produces no trades. This is by design.

---

## 2. How a trade is created (current code)

### 2.1 Indicator: when a setup is considered (short; long is the mirror)

All must hold on the tick:
- the fast HMA (7) just turned down, within `HMaxTurnBars = 2` bars;
- at the turn the fast HMA is **at or below** the slow HMA (14) (the "softer" turn that distinguishes Slow from Fast);
- no short full signal in the previous 7 bars and no fast-HMA turn up in the last 7 bars;
- `BarsToday > TrendUpBarCount`;
- time before 15:15 (`CalcTime(SessionEndTime, -45)`);
- `AvgATR > 0`.

### 2.2 Basic setup and gates

| Flag | Test (short shown) | Limit | Role |
|---|---|---|---|
| C1 | trend length `>= HMinTrendBars` and the trend started today | 7 | basic setup |
| C2 | `DeltaATRs >= HMinATRs` and `DeltaPips >= HMinDeltaPips` | 6 ATR, 30 pips | basic setup |
| C4 | `Angle >= HMinAngleLim` | 19 | basic setup |
| **C6** | `CVDReady and CVDSpeedPct <= -20` | 20 | **entry** |
| **C13** | `CVDReady and CVDDeltaPct <= -10` | 10 | **entry** |
| C10 | `CVDReady and CVDAcelPct <= -30` on this bar or the previous one | 30 | logged |
| C8 | `PipSpeed <= -0.50` (direction-aligned) | 0.50 | logged |
| C11 | `0.7 <= ATRsFromHma <= 1.5` (long 0.6 to 1.5) | | logged |
| C5 | PipSpeed flipped from >= 0.6 to <= -0.6 within 2 bars | 0.6 | logged |
| C7 | `PipSpeedTrendPct <= 75` | 75 | logged |
| C9 | `HMAGapCV <= 0.9` and `HMAGapStdDev <= 0.50` | | logged |
| C3, C12 | not calculated | | always 0 |

**Entry rule: `C6 And C13`, both sides.** The full signal is posted once per bar, on the first tick the rule holds. Flags reset at the start of each bar and are re-evaluated every tick.

### 2.3 Strategy entry

- While flat, the strategy reads the FULL map for **this bar or the previous bar** (FIX-S1). It records `SignalBar` and the direction.
- Limit order at the signal-tick close ± 1 pip, for up to `MaxBarsFromSignal = 1` bar, only if price hasn't moved against the signal. Otherwise an `Entry,...,None` order row is logged.
- Size `NumUnits(20000, 20)`. No new entries after 15:15. `TradedSignalBar` blocks re-entry on the same signal.
- **Initial stop:** the slow-HMA high (short) or low (long) of the last 3 bars, but at least 1 pip and at most 2.8 ATR from the entry limit (FIX-S4).

### 2.4 Strategy exits (long shown; short is the mirror)

| Phase | Stop | Profit taking / other exits |
|---|---|---|
| 1 Full position | `max(stop, Close − 2.8 ATR)`, then `Lowest(HMASlow, 20)` **only if it is below the price** (FIX-S4) | `LX_Prof_0`: 1/3 of the shares at `max(entry limit, Close) + 1.5 ATR` (limit). FailToMove after 8 bars (close < entry + 1 ATR and PipSpeed < 0) sets the stop to `max(entry, close)`, i.e. exit now. |
| 2 After Prof_0 | `max(stop, entry + 0.5 ATR, HMASlow[1] − 1.5 ATR, Close − 2.3 ATR)` | `LX_CVD`: all shares when `CVDReady and CVDAcelPct <= −30`, limit at `Low[1]`. `LX_Prof_1`: half at `Low[1]` once Close ≥ entry + 3 ATR, fast HMA below slow and PipSpeed < 0. |
| 3 Runner | `max(stop, HMAFast − 1.5 ATR, Lowest(HMASlow,10)[1])` | `LX_Prof_2` at `Low[1]` on an HMA cross-under, once Close ≥ Prof_1 + 2 ATR |
| Always | `LX_StpLoss` stop resent every tick | `LX_1530` at market after 15:55; `LX_Reversal` at market when the partial map holds an opposite setup on this bar or the previous one |

A stop that is already past the price fills at once, like a market order. The owner wants that behaviour for the phase-2 stop and FailToMove ("exit if the trade starts going against").

---

## 3. Code changes made in December 2026 (fix numbers as in the file headers)

**Indicator `AtsSlowReversal.ind.fixed.txt`**

| Fix | Change | Why it matters for analysis |
|---|---|---|
| FIX-1 | Log column `SignalSent` = the study's own SignalSent (full signal). Old value kept in new last column `PartialSignal`. One log writer for all rows. | Before, every basic setup looked like a signal (1,188 "signals", only 185 met C6 & C13). |
| FIX-2 | CVD read only when `MapNN.Exists`. New column `CVDReady`. CVD columns **empty** when missing. C6, C10, C13 can't pass on missing data. | 49% of setups in the December data had CVD logged as 0 that was really missing. |
| FIX-3 | `<log>-trigger.csv`: one row per signal, on the tick it fired, same columns as the main log. | Main-log values come from a later tick; 5 of 29 trades showed C6 or C13 false in their own row. |
| FIX-4 | Session cutoff with `CalcTime` (15:15). | |
| FIX-5 | No setups while `AvgATR = 0`. | |
| FIX-6 | `AvgATR` logged with 2 more decimals. | |
| FIX-7 | Params file written once per run (now one shared `AtsSlowReversal-ind-params.csv`): every threshold and `EntryRule,C6&C13`. | The analysis reads the limits actually used. |
| FIX-8 | Rows for the 20 bars after a setup use the direction of the **most recent** setup for `ATRsFromHma`/`ATRsFromSlowHma`. | Wrong sign after a short-then-long sequence. |
| FIX-9 | Trigger file name set right before each write. | Fixed MultiCharts error `Can't open/create file : ""`. |
| FIX-10 | Main-log rows buffered and written once per bar. | Thousands of open/close per minute caused `Can't open/create file`. |

**Strategy `AtsSlowReversal.signal.fixed.txt`**

| Fix | Change |
|---|---|
| FIX-S1 | Signal read from this bar **or the previous bar** (the indicator may post on a bar's last tick after the strategy ran it). |
| FIX-S2 | Signal map entry no longer removed; `TradedSignalBar` blocks re-entry. |
| FIX-S3 | Session times with `CalcTime`: entries until 15:15, exit at 15:55. |
| FIX-S4 | Initial-stop guard (min 1 pip, max 2.8 ATR) and phase-1 ratchet only on the correct side of the price. |
| FIX-S5 | CVD read with `MapNN.Exists`; the CVD exit can't fire on missing data; CVD columns empty when missing. |
| FIX-S6 | Orders log: entry names `LE_SlowRev`/`SE_SlowRev` (were `..._PrcQuickRev`); Prof_0 rows show the real 1/3 size; `SX_Prof_1` name; post-exit rows `PostExit,None,Position` with a header check. |
| FIX-S7 | Trades log columns `Prof0Filled, Prof0Shares, Prof0Price, InitStop`; `Prof0Filled` is also set the moment the partial fill is seen. |
| FIX-S8 | Signals log: `Symbol, Interval, MarketPosition` at the end. |
| FIX-S9 | Legs log: one row per exit leg. |
| FIX-S10 | Orders header typo `CCVDDeltaPct` → `CVDDeltaPct`. |
| FIX-S11 | Strategy params file. |
| FIX-S12 | Order and signal rows buffered and written once per bar. |

**How to tell new data from old:** new indicator logs have `CVDReady, C5, PartialSignal` as the last columns and come with `-trigger.csv` files and a params file; new order logs name entries `LE_SlowRev`/`SE_SlowRev` and use `PostExit` rows. Never pool old and new data without flagging it.

---

## 4. Files a run produces


**Params files (changed 2026-12-20).** Each strategy now writes **one** shared indicator params file, `AtsSlowReversal-ind-params.csv` in `C:\Invest\logs\ind\`, and **one** shared strategy params file, `AtsSlowReversal-signal-params.csv` in `C:\Invest\logs\signal\`, instead of one file per chart. All charts use the same values. The file is rewritten each run, so it only describes the latest run: **keep each run's logs in their own folder** (with its params files) if settings change between runs. Logs from before this change still have per-chart `<log>-params.csv` files; the scripts read those first and the shared file otherwise.

### 4.1 Indicator logs (`C:\Invest\logs\ind\`)

Name: `AtsSlowReversal-<Symbol>-<BarType>-<Interval>-<HMinTrendBars>-<PipSpeedLimit>-<HMinAngleLim>-<HMinDeltaPips>-<CVDSpeedPctLim>-<CVDAcelPctLim>-<CVDSpeedPctLim>-<MaxBarsBack>-<run date yyyyMMdd>-<run time HHmmss>.csv`. One file per chart per run (the date/time is when the run started, not the bar date). If the file names you get contain the bar date instead, the code was changed after this document: check it.

| File | Rows | Use |
|---|---|---|
| `<name>.csv` (main log) | every tick while the basic setup holds, plus one row at bar close for each of the 20 bars after a setup | setup values (last setup tick) and forward bars (bar-close rows give Close, High, Low) |
| `<name>-trigger.csv` | one row per full signal, on the tick it fired | the values the strategy actually acted on |
| `AtsSlowReversal-ind-params.csv` (one per strategy; older runs: `<name>-params.csv` per chart) | `Name,Value` | thresholds and `EntryRule` used in that run |

Main-log columns: `Symbol, BarDate, BarTime, BarNumber, Tick, Interval, BasicSetup, SignalSent, CVDSpeedPct, CVDDeltaPct, CVDAcelPct, CVDAcelPct_1, DeltaATRs, AvgATR, BarATR, TrendBarCount, Angle, PipSpeed, PipSpeedNorm, PipSpeedAcel, PipSpeedAcelNorm, ATRsFromHma, ATRsFromSlowHma, DeltaPips, PipSpeedTrendPct, HMAGapStdDev, HMAGapMean, HMAGapCV, C1, C2, C3, C4, C6, C7, C8, C9, C10, C11, C12, C13, High, Low, Close, computertime, CVDReady, C5, PartialSignal`.

- `BasicSetup` = ±1 on rows where C1, C2, C4 hold; `SignalSent` = ±1 once the full signal has fired in that bar.
- Empty CVD = missing (CVD study hadn't written the bar), not zero.
- Indicator values depend on `TrendBarCount`, so they are only meaningful on the setup bar.

### 4.2 Strategy logs (`C:\Invest\logs\signal\`)

Prefix `<LogPath>` = `AtsSlowReversal-<Symbol>-<BarType>-<Interval>-<HMASlowLength>-<HMAFastLength>-<DeltaLimitPips>-<ATRsFromHmaLim>-<PipSpeedLimit>-<ATRsFromHmaLim>-<MaxBarsBack>-<SessionEndTime>` (strategy settings; the merge script reads Symbol, BarType and Interval from positions 2–4). The orders, legs and signals files add the **bar date**, so a run spanning many days produces one file per chart per day. The trades file adds the bar date and exit-bar time; the params file adds the run date and time.

| File | Rows | Columns |
|---|---|---|
| `<LogPath>-<date>-orders.csv` | every order on every tick it is live, plus `PostExit` rows for 9 bars after an exit | `R/T, Shares, Purpose, Type, Name, Market, Limit, Stop, BarDate, BarTime, Close, TickCount, BarNumber, SignalBar, BarsInTrade, ExitRevSignal, EntrySignal, CVDDeltaPct, CVDSpeedPct, CVDAcelPct, PipSpeed, ATRsFromHma, computertime` |
| `<LogPath>-<bar date>-<exit-bar HHmmss>-trades.csv` | one row per closed position (the time in the name is the exit bar's, so usually one file per trade) | `Symbol, EntryDate, EntryTime, EntryName, EntryPrice, ExitDate, ExitTime, ExitName, ExitPrice, Shares, Profit/Loss, BarNumber, SignalBar, R/T, Prof0Filled, Prof0Shares, Prof0Price, InitStop` |
| `<LogPath>-<date>-legs.csv` | one per exit leg | `Symbol, Interval, SignalBar, Leg, Side, EntryPrice, ExitName, ExitDate, ExitTime, ExitPrice, PriceSource, Shares, Profit, InitStop` |
| `<LogPath>-<date>-signals.csv` | every tick while a signal is pending and the strategy is flat | `BarDate, BarTime, BarNumber, TickCount, SignalBar, EntrySignal, Close, CVDDeltaPct, CVDSpeedPct, CVDAcelPct, PipSpeed, computertime, Symbol, Interval, MarketPosition` |
| `AtsSlowReversal-signal-params.csv` (one per strategy; older runs: `<LogPath>-<run date>-<run time>-params.csv` per chart) | once per run | `Name,Value`: entry names, entry order, initial-stop rule, exits, all stop/target/session/CVD-exit settings |

Notes:
- **Trades log:** `Profit/Loss` is the whole position. `ExitName`/`ExitPrice` are the **last** exit only. With `Prof0Filled = 1`, P/L ≈ (Prof0Price − EntryPrice) × Prof0Shares + (ExitPrice − EntryPrice) × the rest (sign flipped for shorts).
- **Legs log:** partial legs (`LX_Prof_0`, `LX_Prof_1`) are logged at their **limit price** (`PriceSource = limit`; a limit can fill better); the final leg uses MultiCharts' fill price (`fill`). Legs should add up to close to the trade's P/L.
- **Signals log:** a signal that never appears here was never seen by the strategy (because the strategy writes a row on every tick it holds a signal while flat).
- **Orders log:** the `Limit` on stop-loss rows is a reference, not a real order. `PostExit` rows are tracking rows, not orders. The CVD columns are the strategy's reading at that tick.

---

## 5. The Python tools and how to use their outputs

### 5.1 `merge_trade_and_orders.py` (v2)

```
python merge_trade_and_orders.py [-r] [--signal-dir C:\Invest\logs\signal] [--out-dir C:\Invest\logs\merged] [--folders a,b] [--extra-dir X]
```
Processes all three strategies (AtsSlowReversal, AtsFastReversal, AtsTrendAcceleration) in one pass. Run it only after the replay has stopped.

| Output (`C:\Invest\logs\merged\`) | Contents |
|---|---|
| `AtsSlowReversal-trade-order-merge.csv` | trade columns, then `BarType, Interval`, then `order_<column>` for the 23 order columns. One row per order row; the trade fields are filled only on the **first** row of each trade (forward-fill by trade when reading). The header now describes the rows. |
| `AtsSlowReversal-legs.csv` | all legs logs combined, plus `BarType` and `SourceFile` |
| `AtsSlowReversal-signals.csv` | all strategy signals logs combined, with `Symbol, BarType, Interval` (taken from the file name for old files) |
| `AtsSlowReversal-params.csv` | the strategy params file(s): `Symbol, BarType, Interval, Name, Value, SourceFile`; the shared file has `Symbol = ALL` |

- Orders are matched to trades on **symbol, bar type, interval, BarDate = EntryDate, SignalBar**.
- Orders files that start with a data row (old logs) are read with the known header; old name `CCVDDeltaPct` is renamed.
- Console report: trades without orders (list), order groups without a trade, files read without a header, row counts. **Read it before using the file.**

How to use it:
- Stop path: `order_Name = LX_StpLoss / SX_StpLoss`, `order_Stop` by `order_TickCount` and `order_BarNumber`.
- Skipped entries: `order_Purpose = Entry` and `order_Name = None`.
- Filter `order_Purpose = PostExit` out of any order analysis.

### 5.2 `analyze_reversal_signals.py` (v3)

```
python analyze_reversal_signals.py --logs C:\Invest\logs\ind --strategy AtsSlowReversal [-r] [--split YYYYMMDD]
       [--trades <trades file>] [--legs C:\Invest\logs\merged\AtsSlowReversal-legs.csv]
       [--horizon 20] [--sim-target 2] [--sim-stop 1.5] [--out DIR]
python analyze_reversal_signals.py <old signals.json> --strategy AtsSlowReversal   (legacy data only)
```
It needs `optimizer_constants.py` with `STRATEGIES` next to it, or falls back to a built-in list.

**What it does with the logs.** For each indicator log it reads its params (the log's own `-params.csv` for older runs, else `AtsSlowReversal-ind-params.csv` in the same folder or the `--logs` folder), finds every setup bar (`BasicSetup ≠ 0`), takes the values from the **trigger row** if the signal fired (`values_from = trigger`), otherwise from the last setup tick (`last_setup_tick`), and takes the next 20 bar-close rows (Close, High, Low) from the same file and date. Old-format logs are accepted with a warning (CVD exactly 0 is treated as missing; whether SignalSent fired is unknown). A chart/day replayed twice keeps the latest run. Setups without all 20 forward bars (late in the day, or rows lost to write errors) are dropped from the metrics and counted on the console.

**r_k** (the core measure): `r_k = sg × (close_k − entry_close) / AvgATR`, k = 1…20, sg = +1 long / −1 short. Positive is always good; it measures the entry signal alone, with no exit logic. `entry_close` = close on the values tick.

| Output | Contents | Use it to |
|---|---|---|
| console | setups read/complete, days, split date, warnings, **checks**: share of CVD missing, share of values from the trigger tick, agreement of C6 / C13 / C10 with their limits (CVD ready only), number fired, agreement of the rebuilt entry rule with `SignalSent` | **data checks first**: all agreements should be 1.000 |
| `AtsSlowReversal-rules.csv` | per rule × side × split (train/test/all): `n, per_day, mfe, mae, mfe_hl, mae_hl, oracle (+95% CI), stop_rate, sim (+CI), adj10` | compare filters against **All setups**; trust only what also holds on **test** |
| `AtsSlowReversal-plateau.csv` | `oracle` and `sim` on the grid Delta ≥ {–,0,10,20,30} × Speed ≥ {–,0,10,20,30,40} | check a chosen limit sits on a broad plateau |
| `AtsSlowReversal-signals_scored.csv` | one row per setup: symbol, date, time, bar, direction, interval, entry_close, atr, tick, `values_from`, `fired`, `cvd_ready`, indicators, `f_C*` flags, `p_*` limits, `entry_rule`, `entry_rule_now`, aligned `S, A0, A1, M, Dl, P`, `mfe20, mae20, mfe20_hl, mae20_hl, oracle, sim, stopped, adj10, adj20, complete, split` | custom analysis, and joining to trades |
| `AtsSlowReversal-trades_summary.csv` | per side: `n, net, avg, win, avgR, R_lo, R_hi, R_basis` (day-clustered CI) | headline trade result |

Rules in `rules.csv`: `All setups`, `All setups, CVD ready`, `All setups, CVD missing`, `Current rule (from params)` (C6 & C13 rebuilt from each run's limits), `Signals fired (SignalSent)`, `Old rule C8 C11 C10 C13`, and the Delta/Speed combinations (`Dl>=10`, `Dl>=20`, `S>=20`, `Dl>=10 & S>=10/20`, `Dl>=20 & S>=20`, `Dl>=10 +C8/+C11/+C10`).

Measures: `mfe20`/`mae20` best/worst close r_k; `mfe20_hl`/`mae20_hl` the same from bar highs/lows; `oracle` best r_k before any r_k ≤ −1.5 (ceiling for exits); `stopped` any r_k ≤ −1.5; `sim` +2 / −1.5 / bar-20 close (simple realistic exit); `adj10`/`adj20` r_k minus that day's average move. CIs resample whole days.

`--trades`: give either `AtsSlowReversal-trade-order-merge.csv` (the script keeps only rows with a Symbol, i.e. one per trade) or a `merge_trades.py` merged CSV. R uses `|EntryPrice − InitStop| × Shares` when `InitStop` is present (`R_basis = InitStop`), otherwise `Shares × ind_AvgATR`. `--legs` switches the exit breakdown to one row per exit leg.

**Joining trades to setups:** `Symbol = symbol`, `EntryDate` (MM/dd/yyyy → yyyyMMdd) `= date`, `SignalBar = bar`, `Interval = interval`, side (`EntryName` starts with L/S) `= direction`.

### 5.3 Other scripts

`build_signals.py`, `merge_trades.py` and `symbol_signal_report.py` were updated on 2026-12-20 for the new logs and the shared params files. `merge_trades.py` still takes `ind_*` values from a later tick than the trigger. The optimizers (`ats_param_optimizer.py`, `ats_optuna_optimizer.py`, `ats_feature_importance.py`, `ats_entryscore_weight_optimizer.py`) and the performance report read `<S>-merged.csv`. **`Analysis_scripts_guide.md` explains every script's output and its limits; read it before using them.**

---

## 6. Known problems that remain

1. **Missing CVD is detected, not solved.** The CVD study writes a bar's values after this indicator reads them: on the first tick of most bars, and for whole bars when the replay processes ticks in bursts (~1 ms per tick). Signals can't fire until CVD arrives. Real fixes: replay more slowly, or compute CVD inside the indicator/strategy as a function (needs the AtsFastCVDPct code). MultiCharts has no documented way to set the order in which studies calculate.
2. **Signals the strategy never saw.** In December the strategy saw 30 of 185 full signals (all 30 traded). FIX-S1 handles the timing case; charts without the strategy loaded were the other likely cause. Check: every trigger row should have a strategy signals row.
3. **Write errors.** Buffering cuts file opens 10–20×. Also: don't open logs in Excel during a replay, exclude `C:\Invest\logs` from antivirus and cloud sync, and run the merge after the replay. Rows lost to write errors show up as setups with fewer than 20 forward bars mid-day.
4. **Buffered rows** of the current bar are lost if MultiCharts stops mid-bar.
5. **Two ATRs:** r_k uses the indicator's `AvgATR = AvgTrueRange(36)[1]`; the strategy's stops use `AvgTrueRange(36)`.
6. **Reversal exit on stale setups:** the partial map isn't cleared within a bar.
7. **Not compiled/replayed yet** (see top).

---

## 7. What is known (December data, before the fixes)

Data: Sep 1 – Oct 28 2026 (29 replay days; Sept 8–10, 15–24 and Oct 19 missing), 1,189 setups, 30 trades. Train/test split at Oct 7.

- **Trades:** net −$184, longs −$4 (15), shorts −$180 (15, win 27%). Average R −0.46 (AvgATR basis; CI −0.98 to +0.11). 27 of 30 exits on the stop; median 1 minute in the trade.
- **Entry rule has an edge at signal level.** `C6 & C13` sim: longs +0.36 ATR (CI 0.00 to +0.74, n 88), shorts +0.41 (CI +0.07 to +0.71, n 97). All setups ≈ 0; setups with missing CVD ≈ 0.
- **Shorts:** `Dl ≥ 10 & C8` sim +0.69 (CI +0.36 to +0.99, n 96; test +0.90, n 20). Stable plateau Delta ≥ 10–20 with Speed ≥ 0–10.
- **Longs:** no stable threshold; higher Speed/Delta helps on train and reverses on test (Speed ≥ 40 test −0.55; Delta ≥ 20 test −0.17). Long test results are mostly market drift (adj10 −0.61).
- **The traded signals were the weak ones:** the 24 traded C6 & C13 signals scored sim −0.30; the 161 untraded +0.49 (gap about 2.5 standard errors). Either chance or a selection effect from which signals the strategy could see.
- These numbers use last-tick values and treat half the setups as CVD-missing. Re-check everything on the new run.

Older Slow results (Sep–Nov 2026, earlier code): C11 and C10 added value on top of Delta for longs (old rule fixed-exit +0.47 train / +0.58 test, n 49); shorts weak, C11 hurt shorts. Produced by the old pipeline; treat as hypotheses only. Documents from before that (`AtsPriceQuickReversal_Context.md`, the LLM optimization context) describe **earlier code generations where the C-flags meant different things** (for example C13 = RevATRsPerSec, C12 = HMA alignment, EntryScore weights). Don't compare flag results across those versions.

---

## 8. What to do in the new chat

**Step 0: data checks** (stop and report if any fail):

| Check | Expected |
|---|---|
| Indicator logs have `CVDReady, C5, PartialSignal`; trigger files and `AtsSlowReversal-ind-params.csv` / `AtsSlowReversal-signal-params.csv` exist | yes |
| params files: `EntryRule = C6&C13`, CVDSpeedPctLim 20, CVDDeltaPctLim 10 | as listed (or note the actual values) |
| analyzer console: C6/C13/C10 agreement, entry rule vs SignalSent | 1.000 |
| share of setups with CVD missing; share of signals valued from the trigger tick | report both; missing should fall well below 49% |
| every trigger row has a strategy signals row (merged `signals.csv`) | yes; list exceptions by chart |
| merge report: trades without orders | 0 |
| `EntryName` only `LE_SlowRev` / `SE_SlowRev`; no repeated (Symbol, Interval, SignalBar, date) | yes |
| legs add up to trade P/L (within limit-fill improvement); `Prof0Shares` ≈ round(Shares/3) | yes |
| setups with < 20 forward bars before 15:00 | few (else rows were lost to write errors) |

**Step 1:** trade results by side, exit type (from the legs), day-clustered CIs; R on the InitStop basis.
**Step 2:** link trades to setups; realized R against `sim` and `oracle` for the same signals; compare traded vs untraded signals again.
**Step 3:** entry filters at signal level (rules/plateau, train **and** test), then post-hoc on trades: Speed 20/30, Delta 10/20, C8 for shorts, C11/C10 for longs, C5/C7/C9.
**Step 4:** exits, using `mfe20_hl`/`mae20_hl` and the order stop path: phase-1 stop speed, Prof_0 level and size, breakeven stop, CVD-exit threshold, time to peak.
**Step 5:** report every finding with n, CI and train/test, and say when a result is too small to act on. Prefer plateaus to single best points; keep an untouched period for final checks.
