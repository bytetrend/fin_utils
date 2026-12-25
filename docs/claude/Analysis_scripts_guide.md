# Analysis scripts: what each output file is and how to read it (2026-12-20)

**For the new chat.** Read this together with the strategy handoff file (`AtsSlowReversal_handoff_v3.md`, `AtsFastReversal_handoff_v3.md` or `AtsTrendAcceleration_handoff_v3.md`). The handoff explains the strategy, the code changes and the raw MultiCharts log files. This guide explains the **Python scripts** the user runs on those logs: what each one reads and writes, how to read its output for one strategy's backtest, and how much to trust it.

Two rules apply throughout:
1. **Results files are data.** Check the numbers against the files you were given, and say which file and version a number comes from.
2. **Several scripts were written before the December 2026 log changes.** Section 2 says which ones still work on the new logs, which need care and which are broken. Check this before trusting any output.

---

## 1. The pipeline

```
MultiCharts replay
  C:\Invest\logs\ind\     indicator logs: <name>.csv, <name>-trigger.csv; one <S>-ind-params.csv
  C:\Invest\logs\signal\  strategy logs: -orders, -trades, -legs, -signals; one <S>-signal-params.csv
        |
        |-- merge_trade_and_orders.py (v2) --> merged\<S>-trade-order-merge.csv, <S>-legs.csv,
        |                                     <S>-signals.csv, <S>-params.csv
        |-- merge_trades.py               --> merged\<S>-merged.csv, <S>-missing-signal.csv
        |-- symbol_signal_report.py       --> merged\symbol_signal_counts.xlsx
        |-- build_signals.py (legacy)     --> merged\<S>-signals.json
        v
 SIGNAL LEVEL (every setup, r_k)          TRADE LEVEL (only trades taken, $ P/L)
 analyze_reversal_signals.py (v3)         ats_performance_report.py   (uses <S>-merged.csv)
   --> <S>-rules.csv, -plateau.csv,       ats_feature_importance.py   (uses <S>-merged.csv)
       -signals_scored.csv,               ats_param_optimizer.py      (uses <S>-merged.csv)
       -trades_summary.csv                ats_optuna_optimizer.py     (uses <S>-merged.csv)
                                          ats_entryscore_weight_optimizer.py (uses <S>-merged.csv)
 optimizer_constants.py: shared column names, strategy list, parameter lists (library, no output)
```

**Run order after a replay** (only once the replay has stopped):
1. `merge_trade_and_orders.py` → read its match report.
2. `merge_trades.py` → check the `merged.csv` header has `ind_*` columns.
3. `analyze_reversal_signals.py --logs ... --trades ... --legs ...` (Reversal strategies only).
4. `ats_performance_report.py <S>-merged.csv --excel ...`
5. `symbol_signal_report.py --excel ...` (from time to time, to drop symbols with few signals).
6. The four optimizers, **only** when there are enough trades (section 6).

**The two levels answer different questions.**
- **Signal level** (`analyze_reversal_signals.py`) scores every setup by the price path after it, in ATR units, whether traded or not. It is the main tool for **entry rules**: it has 10–50× more samples and doesn't depend on fills or exits.
- **Trade level** (everything that reads `merged.csv`) scores only trades taken, in dollars, after exits. It is the tool for **what the strategy actually earned** and for **exits**.
- Never report a signal-level edge as trade profit, or the reverse.

---

## 2. Compatibility with the December 2026 logs (check first)

| Script | Works on new logs? | What to watch |
|---|---|---|
| `merge_trade_and_orders.py` v2 | **yes**, written for them | Read the match report. |
| `analyze_reversal_signals.py` v3 | **yes** for Slow/Fast; **no** for TrendAcceleration | Main signal-level tool. |
| `merge_trades.py` (2026-12-20 version) | **yes**, with one caveat (see 2.1) | Indicator values come from a later tick than the trigger. |
| `ats_performance_report.py` | yes, if `merged.csv` is good | Long/short split uses `ind_SignalSent`; trades without it count as **short**. |
| `ats_feature_importance.py`, `ats_param_optimizer.py`, `ats_optuna_optimizer.py` | yes, if `merged.csv` is good | Trades without `ind_SignalSent` are silently dropped. Values come from a later tick than the trigger. |
| `ats_entryscore_weight_optimizer.py` | **only with `--components`** | Default components (`ind_C14`, `ind_C15`, the EntryScore groups) come from an older code generation and aren't in the logs. |
| `symbol_signal_report.py` (2026-12-20 version) | yes | Now counts **full signals**; older reports counted basic setups, so counts drop sharply. Don't compare across that change. |
| `build_signals.py` (2026-12-20 version) | yes | Holds only signals that fired, valued at the trigger tick. For setups vs signals use `analyze_reversal_signals.py --logs`. |

### 2.1 Params files and the `merge_trades.py` fix (2026-12-20)

- **Params files.** Each strategy now writes one shared `<S>-ind-params.csv` (indicator folder) and one `<S>-signal-params.csv` (signal folder) instead of one per chart. The file is rewritten each run, so keep each run's logs in their own folder if settings change. The 2026-12-20 versions of the scripts handle this:
  - `analyze_reversal_signals.py` and `build_signals.py` use a log's own `-params.csv` if it has one (older runs), else the shared file. The analyzer's `Source:` line shows `files_shared_params`.
  - `merge_trade_and_orders.py` writes the shared strategy file's rows into `<S>-params.csv` with `Symbol = ALL`.
  - `merge_trades.py` and `symbol_signal_report.py` no longer read params or trigger files as logs.
- **Earlier `merge_trades.py` bug (fixed).** Older versions read the per-chart `-params.csv` first and took their column list from it, so `merged.csv` came out with only `ind_Name, ind_Value`. **How to spot it:** a `merged.csv` header without `ind_SignalSent`, `ind_CVDSpeedPct`, etc. Re-run with the current script.
- **Remaining caveat.** `merged.csv` takes `ind_*` from the last setup tick of the signal bar, not the trigger tick. Taking them from `<log>-trigger.csv` would be more accurate.
- **Trade columns** come from the **first trades file** read, in both `merge_trades.py` and the performance report. If old trades files (no `InitStop`, `Prof0Filled` …) and new ones sit in the same folder, the new columns can be dropped for all trades. Keep each run in its own folder (both scripts accept `--folders`).

---

## 3. Files from the merge scripts

### 3.1 `merge_trade_and_orders.py` v2 → `C:\Invest\logs\merged\`

The strategy handoff (section 5.1) covers this script in detail. In short:

| File | One row = | Use for |
|---|---|---|
| `<S>-trade-order-merge.csv` | one order row; trade fields only on the first row of each trade | the stop path tick by tick; skipped entries (`order_Purpose = Entry`, `order_Name = None`). Drop `order_Purpose = PostExit` rows. |
| `<S>-legs.csv` | one exit leg | P/L by exit type (`ExitName`); partial exits |
| `<S>-signals.csv` | one tick while a signal was pending and the strategy was flat | did the strategy see every indicator signal? |
| `<S>-params.csv` | one strategy setting; `Symbol = ALL` for the shared file (per chart for older runs) | the settings the run used |

Console report: trades without orders (should be 0), order groups without a trade, files read without a header.

### 3.2 `merge_trades.py` → `<S>-merged.csv`, `<S>-missing-signal.csv`

```
python merge_trades.py [-r] [--folders a,b] [--extra-dir X]
```

- **`<S>-merged.csv`:** one row per trade. It holds all trades-log columns, then every indicator-log column with an `ind_` prefix, taken from the signal bar of that trade. The match is on symbol, date, interval and `SignalBar`.
  - This is **the input of the performance report and the four optimizers**. They need `Profit/Loss` and `ind_SignalSent` (1 = long, −1 = short).
- **`<S>-missing-signal.csv`:** trades whose signal bar has no indicator row with `SignalSent = ±1`.
  - It should be empty or nearly so. With the new logs, a non-empty file means the strategy traded a signal the indicator log doesn't show as fired. Causes: a lost buffered row, a chart run without the indicator, or a previous-bar signal (FIX-S1) whose bar was logged differently. List them.
- Console line: `indicator files N, signals M, values taken from a later tick for K`. K counts signals whose values come from a tick after the signal fired. Today that is most of them.

---

## 4. Signal-level analysis: `analyze_reversal_signals.py` v3

Command, file layout and column list are in the strategy handoff (section 5.2). This section covers **how to read the output**.

### 4.1 Console

Read this first:
- `N setups read, M with all 20 forward bars, D days, dates, split at YYYYMMDD`.
- WARNING lines: files without a params file, or old-format files.
- `Checks:`

| Check | Good value | If not |
|---|---|---|
| `share CVD missing` | as low as possible (Slow, Dec: 0.49 under old logs) | High means the CVD study is late. Signals can't fire on those setups. |
| `values from trigger tick` | equals the fired share | Trigger files are missing or not matched. |
| `C6 == S>=CVDSpeedPctLim`, `C13 == Dl>=…`, `C10 == …` (CVD ready) | **1.000** | The indicator logic or the params file doesn't match the log. Stop and find out why. |
| `entry rule rebuilt == SignalSent fired` | **1.000** | The rule in params differs from what the code fires on. |

### 4.2 `<S>-rules.csv`

One row per rule × side × period (train, test, all).

| Column | Meaning (ATR units, 20 bars after the setup) |
|---|---|
| `n`, `per_day` | setups passing the rule, and per trading day |
| `mfe`, `mae` (`_hl`) | average best and worst close (or bar high/low) |
| `oracle` (+CI) | best close before −1.5 ATR is hit: the **ceiling** a perfect exit could reach |
| `stop_rate` | share that hit −1.5 ATR within 20 bars |
| `sim` (+CI) | simple fixed exit: +2 / −1.5 / bar-20 close. The **realistic** benchmark. |
| `adj10` | 10-bar move minus the day's average move: removes market drift |

How to read it:
1. Start from **`All setups`** (baseline: oracle ≈ 1.7, sim ≈ 0, stop_rate ≈ 0.6 in past runs). A baseline far from this suggests a data problem before a strategy problem.
2. A rule adds value only if **`sim` beats the baseline on test, not just train**, with a CI that excludes 0. The test period is later dates.
3. `oracle` up but `sim` flat means the entries are better but the simple exit doesn't capture it. That points to exit work.
4. Compare `All setups, CVD ready` vs `CVD missing`. A big gap means missing CVD is costing signals.
5. Compare `Signals fired (SignalSent)` with `Current rule (from params)`. They should be nearly identical.
6. Compare the long and short sides separately. In past data they behaved differently.

### 4.3 `<S>-plateau.csv`

`oracle` and `sim` over Delta ≥ {–, 0, 10, 20, 30} × Speed ≥ {–, 0, 10, 20, 30, 40}, by side and period. A good limit sits in a **region** where neighbouring cells are similar on both train and test. A single bright cell is usually noise. Check `n` in each cell.

### 4.4 `<S>-signals_scored.csv`

One row per setup, the most flexible file. Use it for questions the tables don't answer:
- **Join to trades** on symbol, date (`EntryDate` converted to yyyyMMdd), `bar` = `SignalBar`, interval and direction. Compare realized R with `sim`/`oracle` for the same signals, and traded vs untraded signals.
- **Custom filters:** group by any indicator band (Delta 10–20, 20–30 …), time of day, 10- vs 20-tick, symbol. Always use day-clustered CIs and the `split` column.
- **The `p_*` columns** hold the limits that run used. `entry_rule_now` is the rule rebuilt from them. `fired` and `values_from` say whether the signal fired and which tick the values come from.

### 4.5 `<S>-trades_summary.csv`

Per side: `n, net, avg, win, avgR, R_lo, R_hi, R_basis`.
- `R_basis = InitStop` means R = P/L ÷ (Shares × |EntryPrice − InitStop|), i.e. results in units of the initial risk. −1 means a full initial-stop loss.
- `AvgATR` is the fallback for old logs.
- The exit breakdown printed below it comes from the legs file when `--legs` is given. That is the reliable one; the trades log only has the final exit.

---

## 5. Trade-level reports

### 5.1 `ats_performance_report.py`

```
python ats_performance_report.py C:\Invest\logs\merged\<S>-merged.csv --excel <S>-report.xlsx
       [--direction long|short|both] [--symbol X] [--start mm/dd/yyyy] [--end mm/dd/yyyy] [--strategy NAME]
```

Console and Excel output, in the style of a TradeStation performance report:

| Sheet | Contents | Read it for |
|---|---|---|
| Trade Summary | net P/L, gross profit and loss, profit factor, win rate, average win and loss, expectancy, max drawdown, Sharpe and Sortino (daily, annualised ×252), max consecutive wins and losses, max capital in use, exit breakdown | headline result |
| Daily Performance | P/L and win rate per day | whether a few days drive the result; bad dates (data gaps) |
| Performance By Symbol | per-symbol stats | symbols that lose consistently. Few trades per symbol, so treat as a hint, not a filter. |
| Performance By Interval + `Summary (<n>-tick)` | the same summary per bar interval | does the strategy behave alike on 10- and 20-tick charts? |

How to interpret it:
- **Win** = P/L > 0. `Profit/Loss` covers the whole position, including the Prof_0 partial. The `ExitName` breakdown is the **final exit only**; use the legs file for partials.
- **Sharpe/Sortino** come from a few weeks of daily P/L and are very noisy. Don't compare them across runs of different length.
- **Long/short** comes from `ind_SignalSent`. If that column is empty for some trades they are counted as short, so check the long + short counts against the `EntryName` (`LE_*` / `SE_*`) counts.
- Dollar figures depend on share size (`NumUnits(20000, 20)`), so compare runs only with the same sizing.

### 5.2 `symbol_signal_report.py`

```
python symbol_signal_report.py [--folders A,B] [-r] [--strategies S1,S2] [--excel FILE]
```

Output: `symbol_signal_counts.xlsx`.
- **All Strategies sheet:** one row per symbol, with total signals and a column per strategy.
- **One sheet per strategy:** Signals, Long, Short, Files, Intervals, First and Last date. Rows with 0 signals are highlighted.

How to use it:
- Symbols with 0 or very few signals over the whole period are candidates to remove from the replay, which saves replay time.
- A symbol with files but no signals at all can also mean a broken chart (no CVD indicator, wrong bar type). Check that before dropping it.
- Counts now mean **full signals** (`SignalSent = ±1`). Reports made from logs before the fix counted every basic setup.

### 5.3 `build_signals.py`

```
python build_signals.py [C:\Invest\logs\ind] [-r] [-o OUT] [--complete-only] [--pretty]
```

Builds `<S>-signals.json` (or `.csv`/`.jsonl`/`.parquet`): one record per **fired** signal. The 2026-12-20 version:
- takes the entry price and indicator values from the trigger tick (`values_from = trigger`);
- adds `cvd_ready`, the run's limits (`params`), and the closes, highs and lows of the next 20 bars (`fwd_close`, `fwd_high`, `fwd_low`; in CSV output `c1..c20`, `h1..h20`, `l1..l20`);
- still reads old logs (with the shifted-column repair).

`analyze_reversal_signals.py --logs` is still preferred, because it also scores setups that didn't fire. The JSON is for other tools or for old logs (`analyze_reversal_signals.py SIGNALS.json --strategy ...`). `merge_trades.py` and `symbol_signal_report.py` import helper functions from this file, so keep it in the same folder.

---

## 6. The four optimizers (trade level, input `<S>-merged.csv`)

All four share `optimizer_constants.py`:
- **Win** is `ProfitHit = Profit/Loss > 0`. **Expectancy** is mean $ P/L per trade.
- Long and short are always analysed separately, by `ind_SignalSent`.
- `--min-n` defaults to 30 trades per subset. The feature-importance model needs at least 60 per side.
- If `--params` is not given, the candidate columns come from `STRATEGY_PARAM_COLUMNS` (Reversal: CVD values, DeltaATRs, AvgATR, BarATR, TrendBarCount, Angle, the PipSpeed family, ATRsFromHma, ATRsFromSlowHma, DeltaPips, PipSpeedTrendPct, the HMAGap family; TA: the CVD values, ATRs, TwoBarTrueRangeVal, PipSpeed, ATRsFromHma), selected from the file-name prefix.

### 6.1 Limits that apply to all four (state them in every answer)

1. **Sample size.** A run gives about 30 trades for Slow (December). With 15 per side, the optimizers skip or give "LOW CONFIDENCE". Results need **hundreds of trades per side**. Below that, report "not enough data", not a filter.
2. **Range restriction.** Traded signals already passed the entry rule (C6 & C13 for Reversal), so `ind_C6`/`ind_C13` are always 1 and the CVD values never go below the limits. A trade-level optimizer **cannot** test looser limits. Use the signal level for that (section 4, or 6.6).
3. **Values from a later tick.** `merged.csv` takes `ind_*` from the last setup tick, not the trigger. Thresholds on those values include a small look-ahead.
4. **Dollars mix entry and exit effects.** An entry filter found on $ P/L can be an exit artefact. Confirm entry filters at the signal level (r_k).
5. **Multiple testing.** Hundreds of thresholds are tried, so some always look good. Only test-window results, plateaus and repeat confirmation on a later run count.

### 6.2 `ats_feature_importance.py`: does any column carry information?

```
python ats_feature_importance.py <S>-merged.csv [--model random_forest|gradient_boosting] [--cv-folds 5]
       [--params a,b,c] [--no-shap] [--output importance.json]
```

Output, per side: cross-validated **AUC**, then columns ranked by permutation importance (drop in AUC when the column is shuffled), with a direction from the medians of winning vs losing trades, and optional SHAP.

How to read it:
- **AUC first.** ≈ 0.50 (or a warning) means no signal and the ranking is noise. < 0.50 is noise too, **not** an inverse signal. Around 0.55+ means the ranking is worth reading.
- `has_signal` in the JSON is true when AUC − 0.5 ≥ 0.05.
- The importance ranking is a relative order. Near 0 or negative means the column adds nothing.
- `direction_of_effect` says whether higher or lower values go with wins, **not** the threshold.
- A skipped side (< 60 trades) means no verdict yet.
- Past result (Fast, 143 long / 135 short): AUC 0.51 / 0.44, i.e. no signal.

Use it to **shortlist 2–5 columns** for the threshold scripts, not to change the strategy.

### 6.3 `ats_param_optimizer.py`: significance and single/pair thresholds

```
python ats_param_optimizer.py <S>-merged.csv [--min-n 30] [--top-n 8] [--params ...] [--output report.json]
python ats_param_optimizer.py <S>-merged.csv --compare-filter "ind_CVDDeltaPct>=20" --direction short
```

The JSON has one block per side:
- `baseline`: n, hit_rate, expectancy, total_pl. Every filter is compared with this.
- `significance`: Mann-Whitney p per column, with `hit_median`/`loss_median`. The **direction is read from the medians**. p < 0.05 is "secondary signal", p < 0.01 "hard gate candidate".
- `single_param_best`: the best ≥/≤ threshold per column, with n, hit_rate, expectancy, total_pl and improvement. This is a menu, not a recommendation.
- `boolean_flags`: "require flag = 1". With the current rule, C6 and C13 are always 1 for trades.
- `top_combos`: the best AND of two thresholds. This carries the highest overfitting risk. A combo with n right at `min_n` is a warning sign.
- `RECOMMENDATIONS` (console): HIGH confidence only if the filter uses a column that was significant on its own.

How to read it:
1. Start from columns with p < 0.05.
2. Take their threshold from `single_param_best` and check the direction agrees with the medians.
3. Check `total_pl`, not just expectancy: a filter can raise $/trade while losing total profit.
4. Confirm on **another run** with `--compare-filter`, using the same threshold on new trades.
5. Map the column to the strategy input it drives (for example `ind_CVDDeltaPct` → `CVDDeltaPctLim`; `ind_PipSpeed` → `PipSpeedLimit`).

### 6.4 `ats_optuna_optimizer.py`: joint threshold search with a held-out test

```
python ats_optuna_optimizer.py <S>-merged.csv [--params a,b] [--n-trials 1000] [--test-fraction 0.25]
       [--cv-folds 5] [--min-n 30] [--direction long|short] [--output optuna.json]
```

How it works: trades are sorted by `EntryDate`. The last 25% per side is the **test window**, never seen during the search. On the first 75%, Optuna picks for each column none, ≥ or ≤ and a threshold to maximise expectancy, subject to `--min-n`.

Per-side JSON: `clauses` (all must hold), `train_n/expectancy/hit_rate`, **`test_n/test_expectancy/test_hit_rate/test_total_pl`**, `baseline_train/test_expectancy`, `warning`.

How to read it:
- **Only the test block counts.**
  - A filter is a candidate only if test_expectancy > baseline_test_expectancy, test_n ≥ min_n, the train-to-test drop is small, and there is no warning.
  - `test_n = 0` or LOW CONFIDENCE means unconfirmed.
- Keep `--params` short (2–4 columns from 6.2 or 6.3). Searching all columns on a few hundred trades almost guarantees overfitting.
- Use `--cv-folds 3–5` to penalise filters that work on only one slice of the training data.
- **Do not use `--warm-start`.** It seeds the search with single trades' P/L as if they were filter results, which has no statistical meaning and biases the search.
- The original MD's advice to deploy a 13-clause filter on 5 test trades, and its decision table, are too permissive. Use the criteria above.

### 6.5 `ats_entryscore_weight_optimizer.py`: weights for a points score

```
python ats_entryscore_weight_optimizer.py <S>-merged.csv --components "C6:ind_C6:flag,C13:ind_C13:flag,C10:ind_C10:flag,C8:ind_C8:flag,C11:ind_C11:flag,C5:ind_C5:flag,C7:ind_C7:flag"
       [--max-weight 2] [--min-threshold-frac 0.3] [--cv-folds 3] [--output weights.json]
```

This script searches integer weights (0..max) per 0/1 component plus a score cutoff, with the same chronological split. It compares the result with the equal-weight score at its own best cutoff.
- **The default components describe an older code generation** (PatternEntryScore/CVDEntryScore, flags C14/C15). Those columns aren't in the current logs, so the script stops with "column not found" unless `--components` is given.
- For TrendAcceleration use C6, C9, C8, C13, C5. TA's acceleration flag is **C9**; its C10/C11 are always 0.
- With the current rules, the entry flags are constant among trades (C6 = C13 = 1). Only the logged-only flags (C5, C7, C8, C9, C10, C11) can vary.

How to read it:
- `test_expectancy` vs `baseline_test_expectancy` decides.
- Check for a **degenerate** score: `train_n` ≈ `total_train_n`, or several components sharing the top weight with a cutoff near it. That is "take almost everything", not a finding.
- Weight 0 = no added value in this sample.
- On fewer than ~200 trades use `--max-weight 2`. Treat any result as a hypothesis for the next run.

### 6.6 Getting more data into the optimizers: signal-level input

The optimizers only need `Profit/Loss`, `ind_SignalSent`, `EntryDate` and `ind_*` columns. They can therefore run on **all setups** from `<S>-signals_scored.csv`, with `sim` (or `adj10`) as the outcome. That gives hundreds to thousands of rows and removes range restriction and fill selection. The outcome is then in ATR units, not dollars. Keep the file name prefix so the strategy is recognised:

```python
import pandas as pd
s = pd.read_csv('AtsSlowReversal-signals_scored.csv')
s = s[s.complete]                                    # all 20 forward bars present
out = pd.DataFrame({
    'Symbol': s.symbol,
    'EntryDate': pd.to_datetime(s.date.astype(str), format='%Y%m%d').dt.strftime('%m/%d/%Y'),
    'Profit/Loss': s.sim,                            # or s.adj10
    'ind_SignalSent': s.sg,
})
for c in ['CVDSpeedPct','CVDDeltaPct','CVDAcelPct','CVDAcelPct_1','PipSpeed','ATRsFromHma','ATRsFromSlowHma',
          'DeltaATRs','Angle','DeltaPips','PipSpeedTrendPct','HMAGapCV','AvgATR','BarATR','TrendBarCount']:
    out['ind_' + c] = s[c]
for c in ['C5','C6','C7','C8','C9','C10','C11','C13']:
    out['ind_' + c] = s['f_' + c]
out.to_csv('AtsSlowReversal-signals_as_trades.csv', index=False)
```

Read "expectancy" as average ATR per setup. Setups with missing CVD have empty CVD values: drop them (`s.cvd_ready`) for CVD thresholds, or the feature-importance imputer will fill them with medians.

---

## 7. Reading one backtest: suggested order and what to report

1. **Data checks.** Use the merge reports, the analyzer `Checks`, and the handoff's step-0 table. Confirm `merged.csv` has `ind_*` columns, and the long/short counts agree with entry names. Stop and report any failure.
2. **What happened.** From the performance report: net, profit factor, drawdown, per day, per interval. From `trades_summary.csv`: R per side with CIs. From `legs.csv`: P/L by exit type.
3. **Was the entry good?** From `rules.csv`/`plateau.csv`: the current rule vs all setups on train and test, by side, and CVD ready vs missing.
4. **Did the trades capture it?** From `signals_scored.csv` joined to trades: realized R vs `sim`/`oracle` for the same signals, and traded vs untraded signals.
5. **Candidate changes.**
   - Entry: signal level first, then 6.6, then confirm on trades with `--compare-filter` on the **next** run.
   - Exits: from the legs, the order stop path and `mfe/mae/oracle`.
6. **Report each finding with:** n, CI, train vs test, which file it came from, and whether it is a **candidate** or **confirmed**.
   - Confirmed means it held on data not used to find it (a later run or the held-out window) with adequate n.
   - Say plainly when a run is too small to decide anything. With ~30 trades per run, that will be most trade-level questions.

## 8. Files to ask the user for if missing

- The strategy handoff file.
- The merged folder: `<S>-trade-order-merge.csv`, `<S>-legs.csv`, `<S>-signals.csv`, `<S>-params.csv`, `<S>-merged.csv`, `<S>-missing-signal.csv`.
- The analyzer outputs: `<S>-rules.csv`, `-plateau.csv`, `-signals_scored.csv`, `-trades_summary.csv`, and the **console text**.
- The performance report `.xlsx`, and any optimizer JSONs.
- To re-run anything: the raw `ind` and `signal` folders for the run, plus the scripts.

Note the environment from earlier sessions: run Python with `python3 -I`, no internet from the shell, no statsmodels (do clustered statistics in numpy).
