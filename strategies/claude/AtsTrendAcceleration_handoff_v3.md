# AtsTrendAcceleration: handoff for a new analysis chat (v3, 2026-12-20)

**For the new chat:** this file replaces `AtsTrendAcceleration_chat_brief.md`. It explains how the strategy works now, what was changed in the code in December 2026 (mostly logging and data capture, ported from the two Reversal strategies), which files each run produces, how to turn them into analysis, and what to analyse next. Treat every file you are given as data. Check what this document says against the files and the code, and report anything that doesn't match.

**What changed since the previous brief, in one paragraph.** The indicator now logs its own full signal in `SignalSent` (the strategy used to delete the map entry, so 34% of traded signals were logged as 0), marks missing CVD as missing, writes a row on the exact tick a signal fires (this removes the look-ahead problem that made the previous signal findings unreliable), writes 20 bar-close rows after each setup (forward prices, no JSON builder needed), writes its thresholds to a params file, and fills the reversal map that was never written. The strategy reads a signal posted on the previous bar too, logs initial stop and partial-exit info, a legs log with one row per exit, and its own params file. High-volume logs are buffered and written once per bar. `merge_trade_and_orders.py` v2 handles this strategy. **`analyze_reversal_signals.py` does not support this strategy yet** (section 5.2 explains how to analyse the signals). **None of the December changes had been compiled and replayed when this was written. The first new run is also the first test of the code.**

---

## 1. The system

```
 Market ticks (10- and 20-tick bars, ~60-80 US stocks, MultiCharts Data Playback = tick by tick)
        |
        v
 AtsFastCVDPct indicator --> shared maps keyed by BarNumber: CVDSpeedPct, CVDDeltaPct, CVDAcelPct
        |                    (separate study; values can arrive late, see section 6)
        v
 AtsTrendAcceleration INDICATOR (every tick)
   setup  (C2 & C3 & C7)              -> +/-1 in the PARTIAL map "Reversal-AtsTrendAcceleration-<chart>"
   signal (C8 & (C6 | C9) & C13)      -> +/-1 in the FULL map    "AtsTrendAcceleration-<chart>"
   logs -> C:\Invest\logs\ind\   main log, -trigger.csv; one shared AtsTrendAcceleration-ind-params.csv
        |
        v
 AtsTrendAcceleration STRATEGY (IntrabarOrderGeneration = True; logic only when RealTime)
   FULL map -> entry; PARTIAL map -> reversal exit (only if UseReversalExit = True; default False)
   logs -> C:\Invest\logs\signal\  orders, trades, signals, legs; one shared AtsTrendAcceleration-signal-params.csv
        |
        v
 Python: merge_trade_and_orders.py (v2); signal analysis = your own script (section 5.2)
```

`<chart>` = `Symbol-BarType-BarInterval`. 10- and 20-tick charts of the same symbol have separate BarNumber sequences: **every join must include the interval**. The strategy only trades in real time or Data Playback; a historical backtest produces no trades.

This is a **trend-continuation** strategy (enter in the direction of a fresh HMA cross when price has stretched away from the slow HMA with a wide two-bar range), not a reversal.

---

## 2. How a trade is created (current code)

### 2.1 Indicator (short shown; long mirrors with `>=` and positive values)

Context, all required: fast HMA (7) crossed under slow HMA (14) on this bar or the 2 before; fast HMA turned down on this bar or the previous one; fast HMA more than 0.5 ATR below the slow HMA; time before the entry cutoff (`CalcTime(SessionEndTime, -30)` = 15:30); `AvgATR > 0`.

| Flag | Test (short) | Code default | Role |
|---|---|---|---|
| C2 | `ATRsFromSlowHma <= MaxATRsFromHma`, where `ATRsFromSlowHma = (HMASlow − Close)/AvgATR` | 2.5 | setup |
| C3 | `ATRsFromSlowHma >= MinATRsFromHma` | 1.3 | setup |
| C7 | two-bar true range `>= TwoBarTrueRangeFactor × AvgATR` | 1.5 | setup |
| C8 | `PipSpeed <= −PipSpeedLimit` | 0.3 | **entry** |
| C6 | `CVDReady and CVDSpeedPct <= −20` | 20 | **entry** (or C9) |
| C9 | `CVDReady and CVDAcelPct <= −30` on this bar or the previous one | 30 | **entry** (or C6) |
| C13 | `CVDReady and CVDDeltaPct <= −10` | 10 | **entry** |
| C5 | `TrueRange >= TrueRangeFactor × AvgATR` | 1.2 | logged only (not in any rule) |

**Entry rule: `C8 And (C6 Or C9) And C13`** (params file: `EntryRule,C8&(C6|C9)&C13`).

**Limits conflict, check first:** the previous brief listed PipSpeed 0.6, TwoBarTrueRange 2, MaxATRsFromHma 2.0, Speed 30, Accel 40, and `ATRsFromSlowHma` measured from the bar's **High**. The code defaults are those in the table and the current code measures from **Close**. Chart inputs can override defaults; **the params file of each run records the values actually used**. Use it and report which values the run had.

The log column named `ATRsFromHma` holds `ATRsFromSlowHma`. `HMASlowSignal` is the slow HMA at the setup.

### 2.2 Strategy entry

- While flat, reads the FULL map for this bar **or the previous one** (FIX-S7); records `SignalBar`.
- Short: if `Close <= EntryStopPrice` (signal close − 1 pip, i.e. price hasn't bounced back), sends `SellShort` limit at `Close − EntryPipLimit (1) pip`, for up to `MaxBarsFromSignal = 1` bar. Long mirrors. Otherwise an `Entry,...,None` order row is logged.
- Size `NumUnits(20000, 20)`. Entries until 15:15 (strategy `SessionEntryMinutesLimit 45`; the indicator stops setups at 15:30). `TradedSignalBar` blocks re-entry on the same signal.
- **Initial stop:** the slow HMA, at least 1 pip and at most 2.8 ATR from the entry limit (FIX-S3).

### 2.3 Strategy exits (long shown)

| Phase | Stop | Other exits |
|---|---|---|
| 1 Full position | ratchet to `HMAFast[3]` **only if below the price** (FIX-S2) | `LX_Prof_0`: 1/3 at `max(entry limit, Close) + 2 ATR` (limit). FailToMove and the phase-1 CVD exit are commented out. |
| 2 After Prof_0 | `max(stop, entry + 0.5 ATR, HMASlow[1] − 1.5 ATR, Close − 1.5 ATR)` | `LX_CVD_1`: all shares **at market** when `CVDReady and Acel <= −30 and Speed <= −30`. `LX_Prof_1`: half at `Low[1]` once Close ≥ entry + 3 ATR, fast HMA below slow, PipSpeed < 0. |
| 3 Runner | `max(stop, HMAFast − 1.5 ATR, Lowest(HMASlow,10)[1])` | `LX_Prof_2` at `Low[1]` on an HMA cross-under once Close ≥ Prof_1 + 2 ATR |
| Always | `LX_StpLoss` resent every tick | `LX_1530` at market after 15:55; `LX_Reversal` only if `UseReversalExit = True` |

---

## 3. Code changes (fix numbers as in the file headers)

**Indicator `AtsTrendAcceleration.ind.fixed.txt`** (FIX-1 to 8 from the earlier chat, 9 to 14 ported in December)

| Fix | Change | Why it matters |
|---|---|---|
| FIX-1 | Long C9 mirrors short (this bar OR previous bar). | Was C10 with AND: long C9 always 0 and long signals stricter. |
| FIX-2 | Cutoff with `CalcTime`. | |
| FIX-3 | No setups while `AvgATR = 0`. | |
| FIX-4 | `SignalSent` = this study's own signal. | 34% of traded signals were logged 0. |
| FIX-5 | `-trigger.csv`: one row per signal on the tick it fires. | Old values came from a later tick: longer-lasting signals looked better (look-ahead). |
| FIX-6 | AvgATR +2 decimals; TwoBarTrueRangeVal with DecP decimals. | 0.02 was logged as 0.0. |
| FIX-7 | Partial (reversal) map written. | Reversal exit could never fire. |
| FIX-8 | Debug plot fixes. | |
| FIX-9 | `CVDReady`; CVD columns empty when missing; C6, C9, C13 False on missing data. | Missing CVD looked like 0. |
| FIX-10 | One log writer; 20 post-setup bar-close rows recompute `ATRsFromHma` with the latest setup's direction. | Forward prices for r_k; no duplicate rows. |
| FIX-11 | Params file with every threshold and `EntryRule` (now one shared `AtsTrendAcceleration-ind-params.csv`). | Real limits per run. |
| FIX-12 | Stop/limit/profit plot lines read slots 120–124 (as the strategy writes). | |
| FIX-13 | Trigger file name set right before writing. | Fixed `Can't open/create file : ""`. |
| FIX-14 | Main-log rows buffered, written once per bar (or > 30,000 chars). | Fixed `Can't open/create file` errors. |

**Strategy `AtsTrendAcceleration.signal.fixed.txt`**

| Fix | Change |
|---|---|
| S1 | Session times with `CalcTime` (entries to 15:15, exit 15:55). |
| S2 | Phase-1 ratchet to `HMAFast[3]` only on the correct side of the price. |
| S3 | Initial-stop guard (1 pip to 2.8 ATR). |
| S4 | Signal map entry no longer removed. |
| S5 | Order names `LE_TrendAcel` / `SE_TrendAcel` (were `..._PrcQuickRev`). |
| S6 | `UseReversalExit` input (default False). |
| S7 | Signal read from this bar or the previous bar. |
| S8 | CVD via `MapNN.Exists`; CVD exit can't fire on missing data; empty CVD columns when missing. |
| S9 | Post-exit rows write the orders header first when the file is new. |
| S10 | Trades columns `Prof0Filled, Prof0Shares, Prof0Price, InitStop`. |
| S11 | Signals log + `Symbol, Interval, MarketPosition`. |
| S12 | Legs log. |
| S13 | Strategy params file. |
| S14 | Orders/signals buffered, written once per bar. |

Earlier fixes from the brief (C1 re-entry after stop-out, C4 `ProfitShares0` reset, C5 trade log filtered on own entry name) remain in the code.

**How to tell new data from old:** indicator logs end with `CVDReady, PartialSignal` and come with `-trigger.csv` files and a params file; orders use `LE_TrendAcel`/`SE_TrendAcel` and `PostExit` rows; trades have `InitStop`. Never pool old and new data without flagging it.

---

## 4. Files a run produces


**Params files (changed 2026-12-20).** Each strategy now writes **one** shared indicator params file, `AtsTrendAcceleration-ind-params.csv` in `C:\Invest\logs\ind\`, and **one** shared strategy params file, `AtsTrendAcceleration-signal-params.csv` in `C:\Invest\logs\signal\`, instead of one file per chart. All charts use the same values. The file is rewritten each run, so it only describes the latest run: **keep each run's logs in their own folder** (with its params files) if settings change between runs. Logs from before this change still have per-chart `<log>-params.csv` files; the scripts read those first and the shared file otherwise.

### 4.1 Indicator logs (`C:\Invest\logs\ind\`)

Name: `AtsTrendAcceleration-<Symbol>-<BarType>-<Interval>-<TwoBarTrueRangeFactor>-<PipSpeedLimit>-<MinATRsFromHma>-<TrueRangeFactor>-<CVDSpeedPctLim>-<MaxBarsBack>-<run date yyyyMMdd>-<run time HHmmss>.csv` (factors are rounded to 0 decimals in the name, so the name does not identify limits; use the params file). One file per chart per run.

| File | Rows | Use |
|---|---|---|
| main log | every tick while C2 & C3 & C7 hold, plus one row at bar close for each of the 20 bars after a setup | setup values and forward prices |
| `-trigger.csv` | one row per signal, on the tick it fired | values the strategy acted on |
| `AtsTrendAcceleration-ind-params.csv` (one per strategy; older runs: `<name>-params.csv` per chart) | `Name,Value` | limits and `EntryRule` |

Columns: `Symbol, BarDate, BarTime, BarNumber, Tick, Interval, BasicSetup, SignalSent, CVDSpeedPct, CVDDeltaPct, CVDAcelPct, CVDAcelPct_1, AvgATR, BarATR, BarATR_1, TwoBarTrueRangeVal, PipSpeed, ATRsFromHma, HMASlowSignal, C1, C2, C3, C4, C5, C6, C7, C8, C9, C10, C11, C12, C13, High, Low, Close, computertime, CVDReady, PartialSignal`. C1, C4, C10, C11, C12 are not used (0). Empty CVD = missing, not zero.

### 4.2 Strategy logs (`C:\Invest\logs\signal\`)

Prefix `<LogPath>` = `AtsTrendAcceleration-<Symbol>-<BarType>-<Interval>-<HMASlowLength>-<HMAFastLength>-<DeltaLimitPips>-<ATRsFromHmaLim>-<PipSpeedLimit>-<ATRsFromHmaLim>-<MaxBarsBack>-<SessionEndTime>` (strategy settings; the merge script reads Symbol, BarType and Interval from positions 2–4). The orders, legs and signals files add the **bar date**, so a run spanning many days produces one file per chart per day. The trades file adds the bar date and exit-bar time; the params file adds the run date and time.

| File | Rows | Columns |
|---|---|---|
| `<LogPath>-<date>-orders.csv` | every order on every tick it is live, plus `PostExit` rows for 9 bars after an exit | `R/T, Shares, Purpose, Type, Name, Market, Limit, Stop, BarDate, BarTime, Close, TickCount, BarNumber, SignalBar, BarsInTrade, ExitRevSignal, EntrySignal, CVDDeltaPct, CVDSpeedPct, CVDAcelPct, PipSpeed, ATRsFromHma, computertime` |
| `<LogPath>-<bar date>-<exit-bar HHmmss>-trades.csv` | one row per closed position (the time in the name is the exit bar's, so usually one file per trade) | `Symbol, EntryDate, EntryTime, EntryName, EntryPrice, ExitDate, ExitTime, ExitName, ExitPrice, Shares, Profit/Loss, BarNumber, SignalBar, R/T, Prof0Filled, Prof0Shares, Prof0Price, InitStop` |
| `<LogPath>-<date>-legs.csv` | one per exit leg | `Symbol, Interval, SignalBar, Leg, Side, EntryPrice, ExitName, ExitDate, ExitTime, ExitPrice, PriceSource, Shares, Profit, InitStop` |
| `<LogPath>-<date>-signals.csv` | every tick while a signal is pending and the strategy is flat | `BarDate, BarTime, BarNumber, TickCount, SignalBar, EntrySignal, Close, CVDDeltaPct, CVDSpeedPct, CVDAcelPct, PipSpeed, computertime, Symbol, Interval, MarketPosition` |
| `AtsTrendAcceleration-signal-params.csv` (one per strategy; older runs: `<LogPath>-<run date>-<run time>-params.csv` per chart) | once per run | `Name,Value`: entry names, entry order, initial-stop rule, exits, all stop/target/session/CVD-exit settings |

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
| `AtsTrendAcceleration-trade-order-merge.csv` | trade columns, then `BarType, Interval`, then `order_<column>` for the 23 order columns. One row per order row; the trade fields are filled only on the **first** row of each trade (forward-fill by trade when reading). The header now describes the rows. |
| `AtsTrendAcceleration-legs.csv` | all legs logs combined, plus `BarType` and `SourceFile` |
| `AtsTrendAcceleration-signals.csv` | all strategy signals logs combined, with `Symbol, BarType, Interval` (taken from the file name for old files) |
| `AtsTrendAcceleration-params.csv` | the strategy params file(s): `Symbol, BarType, Interval, Name, Value, SourceFile`; the shared file has `Symbol = ALL` |

- Orders are matched to trades on **symbol, bar type, interval, BarDate = EntryDate, SignalBar**.
- Orders files that start with a data row (old logs) are read with the known header; old name `CCVDDeltaPct` is renamed.
- Console report: trades without orders (list), order groups without a trade, files read without a header, row counts. **Read it before using the file.**

How to use it:
- Stop path: `order_Name = LX_StpLoss / SX_StpLoss`, `order_Stop` by `order_TickCount` and `order_BarNumber`.
- Skipped entries: `order_Purpose = Entry` and `order_Name = None`.
- Filter `order_Purpose = PostExit` out of any order analysis.

### 5.2 Signal analysis (no ready script yet)

`analyze_reversal_signals.py` v3 only knows the Reversal columns and rules. Two options: extend it (add a TA strategy entry with this column map and rule set), or write a short script. Either way, use the same method as the Reversal analysis so results compare:

1. Read each indicator log with its `-trigger.csv` and the limits from `AtsTrendAcceleration-ind-params.csv`. Setup bars = bars with `BasicSetup ≠ 0`. Values: the trigger row if the bar fired (`values_from = trigger`), else the last setup tick. A chart/day replayed twice: keep the latest run.
2. Forward prices: the next 20 bar-close rows of the same file and date (Close, High, Low). Drop setups with fewer than 20 (count them; many before 15:00 means rows were lost).
3. `r_k = sg × (close_k − entry_close) / AvgATR` (sg = +1 long, −1 short). Measures: `mfe20`, `mae20` (and `_hl` from highs/lows), `oracle` (best r_k before any r_k ≤ −1.5), `stopped`, `sim` (+2 / −1.5 / bar-20 close; +2 matches this strategy's 2 ATR Prof_0), `adj10/adj20` (minus the day's average move). CIs by resampling whole days; chronological train/test split.
4. Aligned values: `S = sg × CVDSpeedPct`, `A0 = sg × CVDAcelPct`, `A1 = sg × CVDAcelPct_1`, `Dl = sg × CVDDeltaPct`, `P = sg × PipSpeed`. Rebuild C6/C8/C9/C13 from the params limits and check they agree with the logged flags (should be 1.000 when CVD is ready), and that the rebuilt rule `C8&(C6|C9)&C13` matches `SignalSent`.
5. Rules to compare: all setups; CVD ready; CVD missing; current rule; signals fired; the C5 true-range filter (TR ≥ 1.2 ATR) on top of the rule; Delta and Speed grids; ATRsFromSlowHma bands; 10- vs 20-tick.

Trades: use `AtsTrendAcceleration-trade-order-merge.csv` (first row of each trade). R = P/L ÷ (Shares × |EntryPrice − InitStop|). Join to setups on Symbol, `EntryDate` (MM/dd/yyyy → yyyyMMdd), `SignalBar`, `Interval`, side.

### 5.3 Other scripts

`build_signals.py`, `merge_trades.py` and `symbol_signal_report.py` were updated on 2026-12-20 for the new logs and the shared params files. `merge_trades.py` still takes `ind_*` values from a later tick than the trigger. The optimizers (`ats_param_optimizer.py`, `ats_optuna_optimizer.py`, `ats_feature_importance.py`, `ats_entryscore_weight_optimizer.py`) and the performance report read `<S>-merged.csv`. **`Analysis_scripts_guide.md` explains every script's output and its limits; read it before using them.**

---

## 6. Known problems that remain

1. **Missing CVD is detected, not solved.** The CVD study often writes a bar after this indicator reads it (first tick of most bars, whole bars in fast replay bursts). A signal can still fire on a later tick once CVD arrives. Real fixes: slower replay, or calculating CVD in this study as a function.
2. **Fill selection.** Previously only ~17% of signals filled, and filled signals drifted worse than unfilled ones (the entry fills mostly when price fails to run). FIX-S7 may change the fill rate; measure it again.
3. **Write errors:** buffering reduces them. Don't open logs in Excel during a replay; exclude `C:\Invest\logs` from antivirus and cloud sync; merge after the replay. Buffered rows of the current bar are lost if MultiCharts stops mid-bar.
4. **Two ATRs:** r_k uses the indicator's `AvgATR = AvgTrueRange(36)[1]`; the strategy uses `AvgTrueRange(36)`.
5. **Partial map not cleared within a bar** (matters only if `UseReversalExit = True`).
6. **Not compiled/replayed yet.**

---

## 7. What is known (data through Dec 15 2026, code before the December fixes)

**Signals (6,772 complete, old signals.json):** average forward return ≈ +1.0 bp (CI +0.7 to +1.4), ≈ 0.2 ATR, flat over bars 1–10, fading by 20. Longs held ≈ +1.0 bp at bar 20; shorts faded to +0.3 bp (not significant). The PipSpeed limit sat in the right place; raising CVD Speed/Accel changed nothing; Min/Max ATRs from HMA showed no independent effect. Candidate: `C5` true range ≥ 1.2 ATR (+1.51 vs +1.02 bp, half the signals kept; train and test both positive). **Unreliable because of look-ahead**: values were logged after the trigger, and return rose with how many ticks the signal lasted (0 ticks −0.03 bp … 10+ ticks +2.51 bp). The trigger file now fixes this; redo the analysis on trigger values. Rough regression: bar-range ratio and PipSpeed mattered, cheaper stocks did better, 20-tick bars beat 10-tick (+1.7 vs +0.9 bp).

**Fills:** 1,147 of 6,772 signals filled (17%). Traded signals drifted −0.16 bp afterwards, untraded +1.08 bp (gap −1.23, CI −1.69 to −0.88). 17% fill on the first signal of a run vs 1% on later ones. Slippage vs signal close ≈ 0.

**Trades (1,163, Sep 1 – Dec 15):** net −$1,075, 39% winners, profit factor 0.80. Longs −$171, shorts −$905. 97% end on the stop. Prof_0 (1/3 at 2 ATR) filled in 26% of trades and those were 99% winners (+$3,586); the other 74% lost ≈ $5.44 each (−$4,661). The stop (slow HMA, 1.3–2 ATR away) against a 2 ATR target is about 1:1.

Those trades include the bugs fixed since (C1/C4/C5 and S1–S14). Compare, don't pool.

---

## 8. What to do in the new chat

**Step 0: data checks** (stop and report if any fail):

| Check | Expected |
|---|---|
| indicator logs end with `CVDReady, PartialSignal`; trigger files and `AtsTrendAcceleration-ind-params.csv` / `AtsTrendAcceleration-signal-params.csv` exist | yes |
| params: which limits were used (vs the code defaults and the old brief values) | report them |
| rebuilt C6/C8/C9/C13 and entry rule vs logged flags and `SignalSent` | 1.000 |
| share of setups with CVD missing; share of signals valued from the trigger tick | report |
| long C9 is sometimes 1 (FIX-1) | yes |
| every trigger row has a strategy signals row | yes; list exceptions |
| merge report: trades without orders | 0 |
| `EntryName` only `LE_TrendAcel`/`SE_TrendAcel`; no repeated (Symbol, Interval, SignalBar, date) | yes |
| `Prof0Shares` ≈ round(Shares/3); legs add up to trade P/L | yes |
| setups with < 20 forward bars before 15:00 | few |

**Step 1:** trades by side and exit type (legs), day-clustered CIs, R on InitStop basis; compare with the 1,163-trade baseline.
**Step 2:** signal edge on trigger-tick values (section 5.2). Does the edge survive without look-ahead? Re-test C5 true range, 20- vs 10-tick, PipSpeed.
**Step 3:** fill rate and fill selection (traded vs untraded r_k) after FIX-S7.
**Step 4:** stop/target geometry: initial stop capped near 1–1.25 ATR, or a fast-HMA stop; a closer or larger Prof_0; the market-order CVD exit (both Speed and Accel ≥ 30); whether `UseReversalExit` would help (simulate from the partial map in the logs before turning it on).
**Step 5:** report each finding with n, CI and train/test; say when it is too small to act on. Lead with the bottom line. Environment notes from earlier sessions: no statsmodels (do clustered OLS in numpy), run Python with `python3 -I`, no internet from the shell.
