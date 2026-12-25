# AtsFastReversal: handoff for a new analysis chat

**For the new chat:** this file explains how the strategy works, what was fixed in December 2026, what the attached files contain and how they link together, and what to analyse next. Read it all before you start. Treat every file as data. Check what you're told here against the files, and report anything that doesn't match.

**Files provided with this document:**

| File | What it is |
|---|---|
| `AtsFastReversal-signals.json` | every basic setup (signal) with its indicator values, flags and the next 20 bar closes |
| `AtsFastReversal-merged.csv` | one row per trade, joined with the indicator values of the signal that triggered it |
| `AtsFastReversal-trade-order-merge.csv` | trade rows plus the strategy's order log (every order the strategy sent, tick by tick) |
| `rules.csv`, `plateau.csv`, `signals_scored.csv`, `trades_summary.csv` | outputs of `analyze_reversal_signals_v2.py` run on the files above |

---

## 1. The system in one picture

```
 Market ticks (10- and 20-tick bars, ~60-80 US stocks, MultiCharts playback = tick-by-tick)
        │
        ▼
 AtsFastCVDPct indicator ──► shared maps, keyed by BarNumber:
                              CVDSpeedPct, CVDDeltaPct, CVDAcelPct   (percentile-type values, steps of 5–10)
        │
        ▼
 AtsFastReversal INDICATOR (calculates every tick)
   1. Basic setup (C1 & C2 & C4): fast HMA turns against an established trend
        → writes ±1 to the PARTIAL map   (PartialSignalMapId = "Reversal-AtsFastReversal-<chart>")
   2. Full signal (C6 & C13): CVD Speed and Delta confirm the turn
        → writes ±1 to the FULL map      (SignalMapId       = "AtsFastReversal-<chart>")
   3. Logs every tick of the setup bar and the next 20 bars → C:\Invest\logs\ind\*.csv
        │
        ▼
 AtsFastReversal STRATEGY (signal, IntrabarOrderGeneration = True, logic only when RealTime)
   - reads the FULL map → places the entry order
   - reads the PARTIAL map → reversal exit (ExitRevSignal)
   - reads the CVD maps → CVD exit
   - logs orders (every tick) and trades → C:\Invest\logs\signal\*.csv
        │
        ▼
 Python tools
   build_signals.py   indicator logs                → AtsFastReversal-signals.json
   merge_trades.py    trade logs + indicator logs   → AtsFastReversal-merged.csv
   (order merge)      trade logs + order logs       → AtsFastReversal-trade-order-merge.csv
   analyze_reversal_signals_v2.py  json (+ merged)  → rules.csv, plateau.csv, signals_scored.csv, trades_summary.csv
```

The indicator and the strategy talk **only through the shared maps**, keyed by `BarNumber` of the same chart, which is identified by symbol, bar type and bar interval.

---

## 2. How a trade is created: indicator → strategy

### 2.1 Indicator: the basic setup (C1, C2, C4)

On a bar where the **fast HMA (7) turns against a trend** (a turn down after an uptrend gives a short; a turn up after a downtrend gives a long):

| Flag | Test | Meaning |
|---|---|---|
| C1 | `TrendBarCount >= HMinTrendBars` | the trend being reversed is long enough |
| C2 | `DeltaATRs >= HMinATRs` and `DeltaPips >= HMinDeltaPips (30)` | the trend moved far enough |
| C4 | `Angle >= HMinAngleLim` | the trend was steep enough |

If C1, C2 and C4 all hold, the indicator writes `+1` (long) or `−1` (short) to the **partial map** for that BarNumber, and sets `BasicSetup = ±1`. In the log, **`SignalSent` is the partial-map value, i.e. the basic setup, not the full signal**. Indicator values depend on `TrendBarCount`, so they are **only meaningful on the signal bar**.

### 2.2 Indicator: the gates (shown for shorts; longs are the mirror image)

| Flag | Test (short) | Status in this run |
|---|---|---|
| **C6** Speed | `CVDSpeedPct <= −CVDSpeedPctLim` (limit **20**) | **required** |
| **C13** Delta | `CVDDeltaPct <= −CVDDeltaPctLim` (limit **10**) | **required**; the short-side sign was fixed this run |
| C10 Accel | `CountIf(CVDAcelPct <= −30, 2) > 0`: current **or** previous bar | logged only |
| C8 PipSpeed | `PipSpeed` beyond `PipSpeedLimit` (0.60) | logged only |
| C11 ATRsFromHma | between the minimum (long 0.6 / short 0.8) and the maximum (1.5) | logged only |

**Entry rule this run: `C6 And C13`.** When it holds, the indicator writes ±1 to the **full map**. Flags are reset at the start of each bar and recalculated on every tick, so a signal can fire on a later tick of the bar once the CVD values arrive. On tick 1 the CVD maps are often still empty and read as 0. Zeros can't pass C6 or C13, so that only delays a signal; it can't create a false one.

### 2.3 Strategy: entry

Every tick while flat, the strategy checks the full map for the current BarNumber. If there's an entry:

1. `SignalBar = BarNumber`, `BuySellEntrySignal = ±1`.
2. For a long: `EntryLimitPrice = Close + 1 pip` and `EntryStopPrice = Close − 1 pip`. For a short, the mirror.
3. For up to `MaxBarsFromSignal = 1` bar, it sends a **limit order** (`LE_FastRev` / `SE_FastRev`), but only if price hasn't moved against the signal (long: `Close >= EntryStopPrice`). Otherwise it logs an `Entry,...,None` order row and skips.
4. Size: `NumUnits(20000, 20)`. Initial stop: `Close ∓ 1.5 × ATR(36)`.
5. **Fixed this run:** once a position has opened from a signal, `TradedSignalBar` blocks any re-entry on the same signal after a stop-out. No entries after `SessionEnd − 100 + 45`, i.e. 15:45.

### 2.4 Strategy: exits, in three phases (long shown)

| Phase | When | Stop | Profit taking |
|---|---|---|---|
| 1 Full position | `CurrentContracts = EntryShares` | `max(stop, Lowest(HMASlow,20), Close − 1.5 ATR)`, tightens quickly | `LX_Prof_0`: **1/3** of the shares at `max(EntryLimit, Close) + 1.5 ATR` (limit). Fail-to-move after 20 bars (close < entry + 1 ATR and PipSpeed < 0) moves the stop to `max(entry, close)` |
| 2 After Prof_0 | `CurrentContracts = EntryShares − ProfitShares0` | `max(stop, entry + 0.5 ATR, HMASlow[1] − 1.5 ATR, Close − 2.3 ATR)` | `LX_CVD`: **all** shares when `CVDAcelPct <= −30`, limit at `Low[1]` (own `CVDExitPrice`, fixed this run). `LX_Prof_1`: half the shares at `Low[1]` once `Close >= entry + 3 ATR`, the fast HMA is below the slow HMA, and PipSpeed < 0 |
| 3 Runner | after that | `max(stop, HMAFast − 1.5 ATR, Lowest(HMASlow,10)[1])` | `LX_Prof_2` at `Low[1]` on an HMA cross-under, once `Close >= ProfitPrice1 + 2 ATR` |
| Always | | `LX_StpLoss` stop order resent every tick | `LX_1530` at market after 15:55. `LX_Reversal` at market when the partial map holds an opposite setup on this bar or the previous one |

**Fixed this run:** `ProfitShares0` is reset for each trade (before, it kept the first trade's size). The CVD exit has its own price, so it no longer overwrites `ProfitPrice1`. The trade log only records `FastRev` entries.

---

## 3. The files and how to use them

### 3.1 `AtsFastReversal-signals.json`: the main dataset

Built by `build_signals.py` from the indicator logs. Structure:

```json
{ "meta": { "strategy", "source_files", "horizon_bars": 20, "signals", "complete_signals",
            "symbols", "dates", "notes", "build_stats": {...} },
  "signals": [ {
      "id": "AAPL-20261103-15166-20-S",          // symbol-date-bar-interval-side
      "symbol", "date", "time", "bar", "interval",
      "direction": "long|short", "signal": 1|-1,   // basic-setup direction
      "tick_first", "tick_last", "values_tick", "values_row_was_shifted",
      "entry_close",                              // close on the FIRST tick of the signal bar
      "atr",                                      // indicator AvgATR on the signal bar
      "indicators": { CVDSpeedPct, CVDDeltaPct, CVDAcelPct, CVDAcelPct_1, PipSpeed, ATRsFromHma,
                      DeltaATRs, TrendBarCount, Angle, DeltaPips, HMAGap..., AvgATR, ... },
      "flags": { "C1": 1, "C2": 1, "C4": 1, "C6": 0|1, "C8", "C10", "C11", "C13", ... },
      "derived": { SpeedAligned, DeltaAligned, AcelAligned, ... },
      "fwd_close": [c1 ... c20],                  // closes of the next 20 bars, same chart
      "fwd_ret_atr": [r1 ... r20],
      "mfe_atr", "mae_atr", "bars_available", "complete" } ] }
```

- **One record per basic setup**, not per trade. That includes setups that never passed C6 & C13. That's what makes the JSON useful: it shows what *would* have happened for every setup, so filters can be compared against a baseline with no exit logic in the way.
- Indicator values and flags come from the **last row of the signal bar that still shows the setup** (`values_tick`), which is the fullest set of CVD values. `entry_close` comes from the first tick.
- Forward closes come from the same symbol, date and **interval**. A missing bar is `null`, and the record is then `complete = false`.

#### The normalized return r_k

$$
r_k \;=\; \text{sg}\cdot\frac{\text{close}_{k}-\text{entry\_close}}{\text{ATR}}, \qquad k=1,\dots,20,\qquad \text{sg}=\begin{cases}+1 & \text{long}\\-1 & \text{short}\end{cases}
$$

**r_k is the gain in the trade's direction k bars after the signal, measured in ATRs.** For example, r_5 = +1.2 means that 5 bars later the price had moved 1.2 ATR in the trade's favour.

Why it's built this way:
- **Dividing by ATR** makes results comparable across stocks and volatility regimes. A $0.10 move means very different things on a $100 stock and a $400 one. The strategy's stops and targets are set in ATR too (stop 1.5 ATR, first target 1.5 ATR), so r_k reads directly against them.
- **Multiplying by sg** puts longs and shorts on the same scale: positive is always good.
- **No exit logic.** r_k measures the **entry signal's** quality alone, so entries and exits can be analysed separately.

Measures built from r_1 … r_20 by the analysis script:

| Measure | Definition | Used for |
|---|---|---|
| `mfe20` / `mae20` | max / min of r_k | how far it went for and against |
| `oracle` | best r_k before any r_k <= −1.5, the initial stop | the most a perfect exit could make, i.e. the ceiling for exit design |
| `stopped` | any r_k <= −1.5 within 20 bars | stop-out rate |
| `sim` | fixed exit: first r_k >= +2 gives +2, first r_k <= −1.5 gives −1.5, otherwise r_20 | a realistic, simple result to check against |
| `adj10` | r_10 minus that day's average move | removes the market's direction that day |

**Limitations:** closes only (no intrabar highs or lows, so real stops and targets fill earlier), and r_k starts from the signal-bar close, not the actual fill price.

**Older JSON files only:** the builder used to accept rows where `signal` wasn't ±1 and multiplied returns by that value. The current builder and `analyze_reversal_signals_v2.py` both guard against this. Check that `signal` is only ±1, and recompute r_k from `fwd_close` if in doubt.

### 3.2 `AtsFastReversal-merged.csv`: trades with their signal values

Built by `merge_trades.py`. One row per **position**, with trade columns followed by `ind_*` columns:

- Trade columns: `Symbol, EntryDate, EntryTime, EntryName, EntryPrice, ExitDate, ExitTime, ExitName, ExitPrice, Shares, Profit/Loss, BarNumber, SignalBar, R/T`.
- `ind_*`: the indicator row of the signal bar. The match is on **symbol, date, interval and `SignalBar`**, taking the last row where `BasicSetup` equals the trade's direction. The interval comes from the file name: `<Strategy>-<Symbol>-<BarType>-<Interval>-…`.
- Result in ATR units: `R = Profit/Loss / (Shares × ind_AvgATR)`.
- **To link a trade to its JSON signal**, join on `Symbol = symbol`, `EntryDate` (converted to `YYYYMMDD`) `= date`, `SignalBar = bar`, `ind_Interval = interval`, and side (`EntryName` starting with `L` or `S`) `= direction`.

Caveats:
- `ExitName` and `Profit/Loss` cover the **whole position**. `ExitName` is only the **last** exit, so a `LX_Prof_0` partial exit followed by `LX_StpLoss` shows up as `LX_StpLoss` with the combined P&L.
- In older runs, the `ind_*` values came from tick 1 and were often 0. In such files, take indicator values from the JSON instead.
- Trades whose signal wasn't found are written to `AtsFastReversal-missing-signal.csv`.

### 3.3 `AtsFastReversal-trade-order-merge.csv`: what the strategy did, tick by tick

This file is a concatenation of two layouts, and **its header doesn't describe its rows**. Parse each row by its number of non-empty fields:

| Fields | Row type | Columns |
|---|---|---|
| 14 | trade | `Symbol, EntryDate, EntryTime, EntryName, EntryPrice, ExitDate, ExitTime, ExitName, ExitPrice, Shares, Profit/Loss, BarNumber, SignalBar, R/T` |
| 23 | order | `R/T, Shares, Purpose, Type, Name, Market, Limit, Stop, BarDate, BarTime, Close, TickCount, BarNumber, SignalBar, BarsInTrade, ExitRevSignal, EntrySignal, CVDDeltaPct, CVDSpeedPct, CVDAcelPct, PipSpeed, ATRsFromHma, computertime` |

- **Order rows have no symbol.** Link them to trades by `BarDate` and `SignalBar`, plus the time window between entry and exit. In the December file only **5 trades** had order rows. Check how many link in the new file before relying on it.
- What the order rows show:
  - `Purpose = Entry` with `Name = None`: the entry was skipped because price had moved against the signal.
  - `Exit` rows for `LX_StpLoss` / `SX_StpLoss`, written **every tick** in a position: the stop price path. `Stop` is the stop price; `Limit` is a reference.
  - `LX_Prof_0`, `LX_Prof_1` and `LX_Prof_2` rows: profit-target prices.
  - `LX_CVD` rows: the CVD exit, with its limit price in `Limit`.
  - `Exit,Sell,Position` rows for up to 10 bars after an exit.
  - The CVD columns are the **strategy's** reading at that tick, not the indicator's.
- **Use it for:** rebuilding how the stop tightened tick by tick; finding when Prof_0 was hit, which the trade log hides; measuring how many entries were skipped; and checking that each exit order behaved as designed.

### 3.4 Outputs of `analyze_reversal_signals_v2.py`

| File | Contents | Use it to |
|---|---|---|
| `rules.csv` | for each rule, side and period (train / test / all): `n, per_day, mfe, mae, oracle (+95% CI), stop_rate, sim (+95% CI), adj10` | compare candidate entry filters against the **"All setups"** baseline; trust only what holds on **test** |
| `plateau.csv` | oracle and sim on a grid of `Dl >= {–, 0, 10, 20, 30}` × `S >= {–, 0, 10, 20, 30, 40}`, by side and period | check a chosen limit sits on a **broad plateau**, not a lone peak |
| `signals_scored.csv` | one row per signal: indicators, flags, aligned values (`S, Dl, A0, A1, M, P`), `mfe20, mae20, oracle, sim, stopped, adj10, adj20, split` | any custom analysis: new filters, time of day, symbol effects, and joining to trades |
| `trades_summary.csv` | for each side: `n, net, avg, win, avgR, R_lo, R_hi` (day-clustered CI) | headline trade result |

Notes:
- CIs are a bootstrap that resamples **whole days**, because signals on the same day are correlated. Train is dates before the split, test is from it on; the December run split at 20261015.
- The console output also has **flag checks** (not saved to a file). Ask for it, or rerun the script.
- The script's `LIMITS['fast']` and the "Current rule" row still describe the **old** rule (C8 & C11 & C10 & C13). For this run, update them to Speed 20 and Delta 10, and add a `C6 & C13` rule.
- The trade summary counts every row in the merged file. Other strategies' trades and re-entries should be gone thanks to the strategy fixes, but check.

---

## 4. What was found before these fixes (December run, Sep–Dec 2026 data)

1. **Baseline, all basic setups:** oracle about 1.7 ATR, `sim` about 0, stop hit within 20 bars on about 60%. A random setup has no edge with a fixed exit.
2. **Only the CVD inputs matter:**
   - Delta ≥ 10–20 and Speed ≥ 10–30 lift the oracle to about 2.1–2.3 on test.
   - The fixed-exit edge mostly fails to hold up on test. Dl ≥ 20 & S ≥ 20 gives `sim` +0.62 on train but +0.08 on test for longs (CI −0.20 to +0.43), and +0.27 on test for shorts (CI −0.15 to +0.67).
   - C11 hurt longs on test. C8 and C10 add little.
3. **Trades:** 110 Fast trades, net −$298, win rate 28%, average R −0.30. Realized R was **0.43 R worse** than the fixed exit on the same signals (CI −0.70 to −0.16). Half the trades exited in the same minute they entered. Long stop-outs averaged −1.09 R. So **exits are where the money is going**.
4. **Bugs found and fixed** (they make the December numbers biased):
   - C6 was still using Speed 40.
   - Short C13 used the wrong sign.
   - The log wrote two layouts, with shifted columns.
   - The builder mixed 10- and 20-tick charts, and counted non-±1 rows as signals.
   - The merge took tick-1 values and ignored the interval.
   - The strategy re-entered on the same signal after a stop-out, short CVD exits could never fill, and `ProfitShares0` was never reset.

---

## 5. Next steps for the new chat

**Step 0: check the data first.**

| Check | Expected |
|---|---|
| `signal` values in the JSON | only ±1 |
| `meta.build_stats`: shifted files / unshifted rows | 0 (logging is fixed) |
| C6 against aligned Speed ≥ 20, C13 against aligned Delta ≥ 10, **both sides** | agreement exactly 1.000 |
| r_k rebuilt from `fwd_close` against the stored `fwd_ret_atr` | no mismatches |
| median `mfe20` | a few ATR (about 2), not tens |
| share of signals with Speed = Delta = 0 at `values_tick` | small |
| repeated (Symbol, SignalBar, interval) in the merged trades | none (re-entry block) |
| `EntryName` values | only `LE_FastRev` / `SE_FastRev` |
| long and short counts by `ExitName` | no unexplained asymmetry; short `SX_CVD` should now appear |
| full signals (C6 & C13 in the JSON) against trades | most full signals should have a trade or a logged skipped entry |

**Step 1: trade results.** Net, win rate, average R by side, exit-type breakdown, day-clustered CIs. Aim for at least 150–200 trades per side before drawing conclusions.

**Step 2: link trades to signals.** For the same signals, compare realized R with `sim` and `oracle`. The gap (realized − sim) measures what the current exits cost or gain. Repeat by exit type and by side.

**Step 3: post-hoc entry filters on the traded signals:**
- Speed ≥ 20 / 30 / 40;
- Delta ≥ 10 / 20;
- adding C8, C10 or C11.

Use `plateau.csv` and `rules.csv` for the signal-level view. Prefer filters that improve on the baseline in **both** train and test.

**Step 4: exits, the main opportunity.** Use r_1 … r_20 to simulate alternative exits on the full-signal set, and the order rows to see what the real stop did:
- **Stop tightening speed:** phase 1 pulls the stop to the slow-HMA extreme almost immediately. Test a delay, or a minimum of 1.5 ATR for the first N bars.
- **First target:** `ProfitATR0` at 1.0 / 1.5 / 2.0 ATR, and its size, 1/3 against 1/2.
- **Time to peak:** in earlier data the best close came at a median of bar 10–11, with only 35% peaking in bars 1–5. Exits that act inside 1–3 bars are likely cutting winners.
- **Breakeven / +0.5 ATR stop after Prof_0**, and the CVD exit threshold.

**Step 5: report** each finding with its sample size, CI and train/test result, and say plainly when a result is too small or too noisy to act on.

---

## 6. Known limits and open items

- **Closes only** in the JSON. Highs and lows (`fwd_high` / `fwd_low`) would make MFE, MAE, oracle and the stop simulation exact.
- **The trade log records only the final exit.** Partial exits can only be rebuilt from the order rows.
- **The reversal exit can fire on a stale setup.** The partial map is never cleared within a bar, so `LX_Reversal` can fire on a setup that showed for a few ticks and was gone by the bar's close. Worth testing later.
- **Two ATRs.** `R` uses the indicator's `AvgATR`; the strategy's stops use `ATR(36)`. They're close but not identical.
- **Multiple testing.** Many rules and limits get tested. Prefer plateaus to single best points, and keep a period of data that has never been used to choose anything.
- **Scripts.** `build_signals.py`, `merge_trades.py` and `analyze_reversal_signals_v2.py` (with its guide, `analyze_reversal_signals_v2.md`) can be provided on request. The strategy code is `AtsFastReversal.signal.txt`.
