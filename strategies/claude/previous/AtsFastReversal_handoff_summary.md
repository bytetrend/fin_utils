# AtsFastReversal: handoff summary for a new chat

Scope: AtsFastReversal only. Slow and TrendAcceleration are excluded on purpose.
Purpose: carry the decisions, evidence and the plan for the next backtest into a new chat, so the new trades can be analyzed against them.

---

## 1. Setup

MultiCharts (PowerLanguage), 10-tick bars, many symbols (about 60). Signal bar fires when:
- C1: `TrendDnBarCount >= HMinTrendBars`
- C2: `DeltaATRs >= HMinATRs`
- C4: `Angle >= HMinAngleLim`

Entry rule today: `C8 And C11 And (C6 And C10)`
- C6 = `CVDSpeedPct >= CVDSpeedPctLim`
- C8 = `PipSpeed >= PipSpeedLimit` (flip condition)
- C10 = `CountIf(CVDAcelPct >= CVDAcelPctLim, 2) > 0` (the user says it does NOT use `CVDAcelPct[1]`)
- C11 = `ATRsFromHma` in [`MinLong`/`MinShort`, `Max`]
- C13 = `CVDDeltaPct >= CVDDeltaPctLim` (not in the entry rule today)
- C7 = `PipSpeedTrendPct <= HMaxPipSpeedTrendPct`

Current limits (user-stated): `CVDDeltaPctLim 10`, `CVDSpeedPctLim 40`, `CVDAcelPctLim 40` (30 in the latest code file), `PipSpeedLimit 0.60`, `ATRsFromHmaMaxLim 1.5`, `ATRsFromHmaMinLongLim 0.6`, `ATRsFromHmaMinShortLim 0.8`.

Exit logic (code version `_2a40a5`): `ProfitATR0 1.5`, `StopLossMaxATRDelta 1.5`, initial stop `Close -/+ 1.5*ATRValue`, `ATRLength 36`, `FailToMoveBars 20`. Three phases: full position, after the 1/3 profit leg, runner. Uses `ExitRevSignal`, CVD exits and HMA (jtHMA 7/14).

Important: indicator values are only valid on the signal bar because they depend on `TrendBarCount` (the HMA rise). Signals can't be evaluated on later bars from the same indicators.

## 2. Conventions used in the analysis

- Direction alignment: multiply CVD and PipSpeed values by sg (+1 long, -1 short). Names: `S` (Speed), `A0` (Accel), `A1` (previous-bar Accel), `M = max(A0, A1)`, `Dl` (Delta), `P` (PipSpeed).
- Forward move: `fwd_ret_atr = sg * (close_k - entry_close) / AvgATR`. "adj10" / "adj20" subtract that day's market drift (mean of sg*r_k over all that day's signals).
- Trades: `R = (Profit/Loss) / (Shares * ind_AvgATR)`.
- Confidence intervals: bootstrap clustered by day (95%).
- Simulated expectancy on forward closes: exit at +2 ATR, -1.5 ATR, or the bar-20 close.

## 3. Datasets analyzed so far (Fast only)

| Data | Size | Notes |
|---|---|---|
| Signal JSON `AtsFastReversal-signals.json` | 3,884 signals, 62 symbols, 26 days (Jul 1 and Nov 2 to Dec 11) | Has 20 forward closes. Source of the gate and score work. |
| Merged trades (first set) | 57 trades | Early findings, mostly not confirmed (see section 5). |
| Merged trades `merged_1` | 468 trades, Jun to Nov 2026 | Net -$843. |

Optuna and param-optimized outputs were also produced. Held-out test sets were n = 14 and 16, so they were treated as low confidence and not used to set limits.

## 4. Decisions and conclusions (the "final" state)

1. **Speed + Accel sum:** no standalone edge, weaker than Speed alone. Not recommended as a single combined metric.
2. **Short side:** no reliable edge anywhere. Treat shorts as unproven and keep long and short analysis separate.
3. **Long side:** `Speed >= 40` is the most consistent single signal-time factor (adj10 +0.42 ATR, CI +0.08 to +0.82). Longs with Speed >= 40 and previous-bar accel < 30: +0.64 (consistent across 3 windows, hypothesis only).
4. **Delta (C13) is the strongest filter found:** in the PipSpeed + ATRsFromHma pool, drift-adjusted 10-bar move by Delta band was 0 to 10: -0.15; 10 to 20: +0.39; 20 to 30: +0.74; 30+: 0.00. Candidate rule: Delta >= 10 or 20 with a cap around 30. Without Delta, Speed >= 40 matters. With Delta, Speed and Accel add little.
5. **Current AND rule on the signals:** 147 signals (5.7 per day), adj10 +0.51 (CI +0.14 to +0.88), halves 0.77 / 0.21, long 0.83, short 0.12.
6. **Which gates can be optional ("fails exactly one gate"):** only Speed fails: n = 102, +0.36. Only Delta fails: n = 28, +0.07. Only Accel fails: n = 10, -1.37. Only ATRsFromHma fails: n = 24, -0.55. Only PipSpeed fails: n = 9, -0.18. So Speed can be optional; Accel and the ATRsFromHma range should stay required.
7. **Confirmation entries (wait for price to move first) destroy the edge** (AND-rule signals drop from +0.51 to about -0.12 / -0.22). This does NOT test an intrabar stop-limit entry. That needs the forward bars.
8. **Previous-bar accel:** the logged C10 equals max(this-bar accel, previous-bar accel) >= 40, while the user says the code does not use `CVDAcelPct[1]`. This discrepancy is UNRESOLVED. Check the code (or the logging) before trusting any Accel result.
9. **Retractions, do not reuse:**
   - "ATRsFromHma <= 1.5 helps" (from 57 trades) did not generalize to 468 trades.
   - Two short-side conclusions were market-drift artifacts.
10. **Exit observations (57 trades only, unproven):** all stop-loss exits were net negative (about -$624 on 39 trades), all CVD exits were winners. A stop cap near 1.5 ATR looked helpful. The breakeven stop was unstable. Entries before 11:00 were better. Re-test on the new trades before acting.

## 5. Hand-built point score (Test 2, exploratory)

Points: Delta 10 to 29: +2 (Delta < 0: -1); Speed >= 20: +1 and >= 40: +1 more; Accel >= 40: +1; PipSpeed >= 0.6: +1; ATRsFromHma in range: +1 (> 1.5: -2).

| Score | Signals per day | adj10 |
|---|---|---|
| >= 7 | 3.3 | +0.72 |
| >= 6 | 6.2 | +0.53 (halves 0.61 / 0.44) |
| >= 5 | 14 | +0.37 (CI +0.17 to +0.57) |
| >= 4 | 21.7 | +0.31 |

A cross-validated fitted score was no better than this simple one. Shorts are weak at every threshold (at >= 5: long +0.60, short +0.10).

Caveats: post-hoc selection and multiple testing, 26 days, signal-time drift effects, and costs and intrabar fills are not modeled. Scores >= 5 or 6 are candidates to test, not proven rules.

## 6. What the next backtest should be

User goal: run many months at looser limits to generate enough trades, then analyze.

**Sweep (suggested):**
- `CVDSpeedPctLim` and `CVDAcelPctLim`: 0 to 50 in steps of 10 (below the current 40).
- `CVDDeltaPctLim`: 0, 10, 20, with a Delta cap of about 30.
- Keep `PipSpeedLimit 0.6` and the ATRsFromHma range [0.6 / 0.8, 1.5] as the baseline; test a wider max (2.0) separately.
- Run long and short as separate analyses.

**Variants to run:**
- Test 1 (OR rule): Speed optional (or any single gate fails), with Accel and the ATRsFromHma range still required and Delta required.
- Test 2 (weighted score): the section 5 point score, with entry thresholds of 5, 6 and 7.
- Optionally compare with a Stop-Limit entry (blocks entry when the setup reverses). This is not testable from the existing data.

**Data to collect:**
- Deploy the forward-bar logger (`FwdLogger_block.txt`, untested PowerLanguage; the most likely compile risk is `Lowest(HMASlowValue,N)[fj]`). It logs 40 bars after each signal: OHLC, ATR, both HMAs, CVD speed/accel/delta, PipSpeed, `ExitRevSignal`, and the rolling-stop inputs.
- Merge with `build_fwd_signals.py` (one record per signal with nested bars, MFE/MAE, `complete`, `crosses_session`). This enables testing "conditions ripen" (lower limits that mature before entry) and the exit logic.
- Per-symbol signal CSVs go through `build_signals.py` to get one JSON.

## 7. How to analyze the new trades (checklist for the new chat)

1. Load the new merged trades. Compute `R`, aligned `S/A0/A1/M/Dl/P`, and split by long and short.
2. Report net P&L, win rate, avg R, exit-type breakdown, and CIs from a day-clustered bootstrap. Check halves or windows for stability.
3. Check each prior finding in section 4 against the new trades: Delta band 10 to 30, Speed >= 40 for longs, which gates can be optional, point score >= 5 / 6 / 7.
4. Note which limits the run used. If limits were loosened below 40 / 40 / 10, trades will include signals that the AND rule excluded, which is what tests Test 1 and Test 2.
5. Compare against the 468-trade baseline (net -$843) and the signal-level results.
6. Resolve the C10 / `CVDAcelPct[1]` discrepancy first.
7. Keep stating small-sample, multiple-testing and drift limits; do not present a post-hoc threshold as proven.

## 8. Files to bring to the new chat

- New merged trades CSV and, if available, the new signal JSON
- `AtsFastReversal_signal_2a40a5.txt` (current strategy code)
- `build_signals.py`, `build_fwd_signals.py`, `FwdLogger_block.txt` (all in `/mnt/user-data/outputs/` of the old chat)
- Optional: `AtsFastReversal-signals.json` (3,884 signals), `AtsFastReversal-merged_1.csv` (468 trades) for baseline comparison
