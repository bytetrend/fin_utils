# Audit checklist: flaws found in AtsFastReversal (Dec 2026)

Use this to check another MultiCharts strategy, its indicator, and the Python tools that process its logs (signal-JSON builder, trade merge, analysis script) for the same problems. The variable names come from AtsFastReversal; the other strategy may use different ones, so match by role. For each item: what went wrong, how to detect it from the code or the data, and the fix.

**How to work:** check the code first. Then confirm with the data: an indicator log CSV, the signal JSON, and the merged trades CSV. Report each item as found, not found, or can't tell (with the reason).

---

## A. Indicator: conditions

**A1. Short-side conditions not mirrored.**
- *What happened:* `C13` (Delta) was `CVDDeltaPct >= CVDDeltaPctLim` for both sides. Then the "fix" was written as `CVDDeltaPct >= -CVDDeltaPctLim`, which is still wrong. The correct short test is `CVDDeltaPct <= -1 * CVDDeltaPctLim`. Shorts were passing on flat or positive Delta and the best shorts were excluded.
- *Detect in code:* for every direction-dependent condition, compare the long and short lines. The short one should flip both the sign of the limit and the comparison.
- *Detect in data:* separately for each side, check the share of rows where the logged flag equals `value*sign >= limit`. Use the logged values. It should be 1.000; anything else means the flag isn't computing what you think. The correct form can be found by testing alternatives like `raw >= -lim` and `raw <= -lim`.

**A2. Limits in the code not the intended ones.**
- *What happened:* `C6` was meant to use Speed ≥ 10 or 20 but still used 40.
- *Detect in data:* for each flag, test agreement with `value >= x` over a range of x. The limit actually in use is the x where agreement is exactly 1.000.

**A3. Flags or setup variables carrying values between bars.**
- *Fix:* reset all flags, `SignalSent`, `BasicSetup` and `TickCount` at the start of each bar, e.g. `If LastBarOnChart = False Or BarStatus(1) = 0 Then ...`, and assign every flag explicitly on every calculation.

**A4. Inputs read before they exist (tick-1 zeros).**
- *What happened:* CVD values come from a shared map (`MapNN.Get(id, BarNumber)`) that another indicator fills partway into the bar. On tick 1 they read as 0. In the logs, 48% of setups had Speed and Delta both exactly 0 because they were logged only at tick 1.
- *Detect:* share of setups whose inputs are all exactly 0, broken down by tick (tick 1 against later ticks).
- *Fix:* log every tick of the signal bar, so later rows carry the real values. Use `MapNN.Exists` before `MapNN.Get`. Make sure a value of 0 can't satisfy an entry condition. Where it could, only evaluate the condition once the value exists.

**A5. Map entries written but never removed.**
- *What happened:* the basic-setup map (`PartialSignalMapId`) is written on the first tick where C1, C2 and C4 hold, and kept even if the setup disappears later in the bar. Anything reading the map (the log's SignalSent column, the strategy's reversal exit) then sees a setup that may not have held at bar close.
- *Check:* whether that's intended. If not, remove the entry when the conditions no longer hold.

## B. Indicator: logging

**B1. Different log statements writing different column layouts.**
- *What happened:* the signal row and the rows for the following bars were written by different FileAppend statements. On the following rows, `SignalSent` was missing and `CVDAcelPct_1` was written twice. Every column from SignalSent to CVDAcelPct_1 was shifted by one, but the row width was unchanged, so nothing looked broken. Speed appeared in the SignalSent column as values like ±5 to ±180.
- *Detect in code:* every FileAppend to the same file must write the same fields in the same order as the header.
- *Detect in data:*
  - Decimal format per column differs between signal rows and other rows. Here "CVDDeltaPct" had no decimals on signal rows and two decimals on others.
  - Chain test: on consecutive bars, the previous-bar column (`X_1`) of bar n should equal column `X` of bar n−1. If it instead equals a neighbouring column, the layout is shifted.
  - The SignalSent column should only ever be 0, +1 or −1.
- *Fix:* use one logging statement, matching the header, for every row.

**B2. SignalSent means something different from its name.** Here it's the basic setup from the partial map, not the full entry signal. Document what each column means. Add a separate `FullSignal` column if full signals need to be identified.

## C. Strategy

**C1. Re-entry on the same signal after a stop-out.**
- *What happened:* after an early stop-out the position was flat, but the signal variables were still set and the signal was within `MaxBarsFromSignal`. A second entry went in on the same signal: 6 extra trades, −$45.
- *Detect in data:* repeated (Symbol, SignalBar, interval) in the trade log.
- *Fix:* a `TradedSignalBar` variable set when `MarketPosition <> 0`, plus `And SignalBar <> TradedSignalBar` on the entry condition.

**C2. Limit exits at a price variable that can be 0.**
- *What happened:* the CVD exit was `Next Bar at ProfitPrice1 Limit` while `ProfitPrice1` was still 0. A sell limit at 0 fills immediately; a buy-to-cover limit at 0 never fills. Short CVD exits almost never happened: 1 against 12 long.
- *Detect in data:* very lopsided exit counts by exit type between long and short.
- *Fix:* give each exit its own price variable, or use `At Market`.

**C3. One price variable shared by two exits.**
- *What happened:* setting `ProfitPrice1` for the CVD exit could then trigger the Prof_1 exit and shift the profit-2 target.
- *Fix:* separate variables, e.g. `CVDExitPrice`.

**C4. Variables for each trade not reset at entry.**
- *What happened:* `ProfitShares0` (the 1/3 partial exit size) was set once and never cleared, so it was wrong when the share count changed.
- *Fix:* reset all per-trade variables when the entry order is placed.

**C5. Trade log problems.**
- *Other strategies' trades:* trades from other strategies on the same chart are logged; filter by `EntryName(1)`.
- *Only the final exit is recorded:* partial exits are invisible; log each exit stage if exits are going to be analysed.

**C6. Order logs writing the wrong column.** One exit logged the Close in the "Market" column and 0 as its limit price. Check that each order-log row matches its header.

## D. Signal-JSON builder (`build_signals.py`)

**D1. Any non-zero SignalSent counted as a signal, and used as the direction multiplier.**
- *What happened:* rows with SignalSent = −30 became signals with returns ×30, giving MFE of about 32 ATR.
- *Fix:* only SignalSent exactly ±1 is a signal. Direction is the sign: +1 long, −1 short.

**D2. Bars grouped by symbol and date without the interval.**
- *What happened:* 10- and 20-tick charts reuse bar numbers, so forward closes from one chart overwrote the other's.
- *Fix:* group by symbol, date and interval; read the interval from the column or the file name. Make ids include interval and side.

**D3. Indicator values from the wrong row.** Use the last row of the signal bar that still shows the setup (`BasicSetup` equals the direction), not the first tick. The entry price stays at the first tick.

**D4. Shifted layout.** Detect it per file with the chain test from B1, and read the shifted rows back into the right fields so old logs stay usable.

## E. Trade merge (`merge_trades.py`)

**E1. Same two mistakes as the builder.**
- The match key didn't include the interval, so a 10-tick trade could get the 20-tick chart's indicator row.
- The indicator row was the first SignalSent row, from tick 1, with zeros.
- *Fix:* key on (symbol, date, interval, SignalBar), and use the same row choice as D3.

**E2. Output file name typo.** The missing-trades file was written as `mising-signal.csv` but moved as `missing-signal.csv`, so it was never moved.

## F. Analysis checks to run on every new run

| Check | Expected |
|---|---|
| Values in the JSON `signal` field | only +1 and −1 |
| Stored forward returns against `direction*(close−entry)/ATR` rebuilt from closes | 0 mismatches |
| Median MFE over 20 bars | a few ATR, not tens |
| Share of setups with inputs exactly 0 | small; break down by tick |
| Each flag against its intended threshold, by side | 1.000 |
| Chain test on the X / X_1 columns | X_1 of bar n equals X of bar n−1 |
| Repeated (symbol, SignalBar, interval) in trades | none |
| Exit types, long against short | no unexplained asymmetry |
| Indicator values in merged trades against the JSON for the same signal | identical |
| Trades with entry names from other strategies | none |
