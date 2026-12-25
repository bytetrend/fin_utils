# AtsFastReversal / AtsSlowReversal: handoff for a new chat

Bring this file, `analyze_reversal_signals.py`, the new run's merged trades CSV and signal JSON, and the strategy and indicator code if it changed.
Ask the new chat to run:
`python analyze_reversal_signals.py <signals.json> --strategy fast --trades <merged.csv>`

---

## 1. How the system works

MultiCharts PowerLanguage, 10- and 20-tick bars, about 60 US stocks. There are two strategies with the same structure. Slow uses a softer HMA turn and slightly different limits.

**Indicator (signal side).** A *basic setup* (C1, C2, C4) fires when the fast HMA turns against a trend:
- C1: trend length `TrendBarCount >= HMinTrendBars`
- C2: `DeltaATRs >= HMinATRs` and `DeltaPips >= HMinDeltaPips`
- C4: `Angle >= HMinAngleLim`

On that bar it computes the gates. Short shown; long is the mirror.
- C6 Speed: `CVDSpeedPct <= -CVDSpeedPctLim`
- C10 Accel: `CountIf(CVDAcelPct <= -CVDAcelPctLim, 2) > 0`. This checks the current **and the previous** bar (confirmed in data: C10 == max(A0, A1) >= limit).
- C13 Delta: `CVDDeltaPct >= CVDDeltaPctLim`. **Bug: not mirrored for shorts.** Fix: `CVDDeltaPct <= -1 * CVDDeltaPctLim`.
- C8 PipSpeed: `AbsValue(PipSpeed) >= PipSpeedLimit` (not direction-aligned; it made no practical difference)
- C11 ATRsFromHma in [MinLong or MinShort, Max]

The basic setup is written to `PartialSignalMapId`, which the strategy uses as `ExitRevSignal`. The full signal is written to the full-signal map (`SignalMapId` in the indicator, `FullSignalMapId` in the strategy).

Indicator values are only valid on the signal bar, because they depend on TrendBarCount.

**Strategy (`AtsFastReversal.signal`).**
- All logic runs only under `If RealTime`. This is by design: indicators need tick-by-tick data, so backtests are playback runs.
- Entry: on the signal bar it reads the full-signal map and places a limit order 1 pip beyond the close. The order only goes in if price hasn't moved against the signal (`Close <= EntryStopPrice` for shorts), within `MaxBarsFromSignal = 1` bar. Size is `NumUnits(Equity 20000, 20)`.
- Initial stop: `Close ∓ 1.5 * ATR(36)`.
- Exits in three phases:
  - Full position: stop tightens to the HMA-slow extreme or 1.5 ATR. 1/3 of the shares exit at `ProfitATR0 1.5` ATR. A fail-to-move rule applies after 20 bars.
  - After that first exit: the stop moves past breakeven to +0.5 ATR. A CVD exit fires when Accel flips. A profit-1 exit at 3 ATR on the HMA cross.
  - Runner: HMA-based trailing stop and a profit-2 exit.
  - Also: a session-end exit and a reversal exit on `ExitRevSignal`.
- Indicator and strategy MaxBarsBack match. Trades and the indicator log merge 1:1 on SignalBar.

**Limits before the tuning run**

| | Fast | Slow |
|---|---|---|
| CVDDeltaPctLim | 10 | 10 |
| CVDSpeedPctLim | 40 | 30 |
| CVDAcelPctLim | 30 | 30 |
| PipSpeedLimit | 0.60 | 0.50 |
| PipSpeedFlipLimit | 1.0 | 0.6 |
| ATRsFromHma (min long / min short / max) | 0.6 / 0.8 / 1.5 | 0.6 / 0.7 / 1.5 |
| HMinDeltaPips | 30 | 30 |

Fast entry rule changed from `C8 & C11 & C6 & C10` to `C8 & C11 & C10 & C13`. Slow's rule is `C8 & C11 & C10 & C13`.

## 2. Analysis conventions

- `sg` is +1 for long and −1 for short. Aligned values: S (Speed), A0 (Accel), A1 (previous-bar Accel), M = max(A0, A1), Dl (Delta), P (PipSpeed), each multiplied by sg.
- `r_k` = forward close return in AvgATR units, aligned to the trade direction. The JSON has **closes only**; highs and lows over the 20 bars would make the next three measures exact.
- `mfe20` / `mae20`: best and worst close over the 20 bars.
- **oracle**: the best close reached before the close hits −1.5 ATR. This is the "exit at the best price" ceiling used to judge entries.
- **sim**: a fixed exit at +2 ATR, −1.5 ATR, or the bar-20 close (realism check).
- **adj10**: r10 minus that day's market drift.
- Confidence intervals: 95% bootstrap, clustered by day.
- Train is Sep 1–Oct 14 2026; test is Oct 15–Nov 17 2026 (signal set Sep 1–Nov 17).

## 3. Findings (Sep–Nov 2026 signals: Fast 4,479, Slow 2,710)

1. **Baseline is high with no edge.** A random setup's oracle is about +1.7 ATR (MFE about +2.3, MAE about −2.5). The 1.5-ATR stop is hit within 20 bars on 60% of setups. Judge filters by **lift over this baseline**.
2. **Only the CVD inputs matter.** Delta, Speed and current-bar Accel raise MFE and shrink MAE in both directions and both periods. Delta, Speed or Accel below 0 is consistently bad.
   - Nothing consistent: PipSpeed, ATRsFromHma, TrendBarCount, Angle, DeltaATRs, PipSpeedTrendPct, HMAGapCV, BarATR, time of day, interval.
3. **Fast: a broad plateau, not a peak.** The oracle rises smoothly from 1.6 to 2.3–2.7 ATR across Delta 10–20 and Speed 10–30. In the table, n/day is setups per day per side on test, and each figure is train → test (fixed-exit figures are test only, long / short).

   | Rule | n/day | Long oracle | Short oracle | Fixed exit, long / short |
   |---|---|---|---|---|
   | All | 30 | 1.73 → 1.58 | 1.69 → 1.62 | −0.07 / −0.08 |
   | Dl ≥ 10 & S ≥ 20 | 4 | 2.45 → 2.60 | 2.45 → 2.28 | +0.38 / +0.44 |
   | Dl ≥ 20 & S ≥ 20 | 2.75 | 2.69 → 2.57 | 2.57 → 2.63 | +0.44 / +0.57 (short CI +0.26 to +0.90) |

   - Grid search over about 15,000 combinations overfits: top train scores of 3.1–3.6 fall to 2.0–2.8 on test. Train/test rank correlation is 0.50 for longs and 0.25 for shorts.
   - C8, C11 and C10 add nothing consistent for Fast but halve the trade count.
4. **Slow: same direction, weaker.**
   - Longs: C11 and C10 *do* add on top of Delta in both periods. The current rule with C13 fixed gives a fixed-exit result of +0.47 → +0.58 (test CI +0.15 to +1.00, n = 49).
   - Shorts: weak on test. C11 hurts shorts.
5. **Swapping Speed for Delta helped Fast longs.** The old rule gave +0.13 adj10; the new rule +0.33 (CI +0.01 to +0.65). Shorts got worse under the new rule because of the C13 sign bug.
6. **Previous 12-trade Fast backtest:** +$54.72, $4.56 per trade (CI −$1.26 to +$10.49), against −$1.80 per trade in the 468-trade baseline. Too few trades to conclude anything.
7. **Path data for exit design** (Fast, Dl ≥ 10 & S ≥ 20):
   - +1 ATR is reached before the stop 67% (long) / 71% (short) of the time; +2 ATR 50% / 53%.
   - The stop is hit before +1 ATR in about 30%.
   - The best close comes at a median of bar 10–11; only 35% peak in bars 1–5.
   - The oracle (about 2.5) far exceeds the fixed-exit result (about 0.4), so exits are where the remaining edge is.

**Retracted earlier ideas:** a Delta cap at 30 (Delta 30+ is fine), Speed ≥ 40 for longs alone, Speed ≥ 40 with previous-bar accel < 30, and "ATRsFromHma must be required for shorts".

## 4. The new tuning run (what was agreed)

Fast and Slow both:
- Entry `If C6 And C13`, with Speed limit 10 (or 20) and Delta limit 10, **C13 sign fixed**.
- C6, C10 and C13 assigned explicitly after the paint blocks, so none of them keeps a value from an earlier bar.
- C8, C10 and C11 **logged but not required**.
- Exits unchanged.

## 5. Checklist for analyzing the new run

1. Confirm the flags in the new JSON: the C13 sign is fixed and C6 uses the new limit. The script prints these checks.
2. Trades: net P&L, win rate, average R by side, exit-type breakdown, day-clustered CI. Target at least 150–200 trades per side.
3. Apply post-hoc filters to the trades: Speed ≥ 10, 20, 30; Delta ≥ 10, 20; and adding C8, C10, C11 (especially C11 and C10 for Slow longs). Compare with the signal-level results above.
4. Then move to exits: compare the realized result per trade against the oracle and fixed-exit results for the same signals, and test the profit-taking level (ProfitATR0), the stop distance and the timing of the 1/3 exit.
5. Keep stating small-sample, multiple-testing and drift limits. Prefer plateaus to tuned points.
