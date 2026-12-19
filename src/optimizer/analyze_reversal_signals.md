# analyze_reversal_signals_v2.py

This script analyses a run of the **AtsFastReversal** or **AtsSlowReversal** strategy at the signal level. It answers three questions:

1. **Are the logs right?** Do the logged flags (C6, C10, C13) really compute what the code is meant to compute, and how many setups were logged with missing CVD values?
2. **Which entry filters add value?** For each candidate rule, it compares the price path after the signal against the baseline of all setups, separately for train and test periods and for longs and shorts.
3. **How did the actual trades do?** This is optional: given the merged trades CSV, it gives net P&L, win rate, the average result in ATR units, and a breakdown by exit type.

It never changes any input file. All results go to the console and to CSV files in an output folder.

---

## When to use it

Run it **after every backtest or playback run**, once you have:

| Input | Produced by | Required |
|---|---|---|
| `<Strategy>-signals.json` | `build_signals.py` (from the indicator logs in `C:\Invest\logs\ind`) | yes |
| `<Strategy>-merged.csv` | `merge_trades.py` (trade logs joined with indicator rows) | no, only for the trade summary |

Typical moments to run it:

- **After changing the indicator.** The flag checks confirm the change works, e.g. a new Speed limit or a corrected short-side C13.
- **Before changing an entry limit.** The rule table and plateau grid show whether a filter holds up on test data or only on train.
- **After a run with trades.** The trade summary shows what the strategy actually made, to compare with what the signals could have made.

Don't use it for exit tuning on its own. It only sees bar closes, not highs and lows, and the trade log only records the final exit of each position.

---

## How to run it

```
python analyze_reversal_signals_v2.py SIGNALS.json --strategy fast|slow [--split YYYYMMDD] [--trades MERGED.csv] [--out DIR]
```

| Argument | Meaning | Default |
|---|---|---|
| `SIGNALS.json` | signal file from `build_signals.py` | (required) |
| `--strategy` | `fast` or `slow`; picks the limits used for the "current rule" row and the flag checks | (required) |
| `--split` | first date of the **test** period. Dates before it are train, dates from it on are test. | median signal date |
| `--trades` | merged trades CSV; adds the trade summary | none |
| `--out` | output folder (created if missing) | `out` |

Requirements: Python 3.9+, `numpy`, `pandas`.

### Examples

Fast, with a fixed train/test split and trades:
```
python analyze_reversal_signals_v2.py C:\Invest\logs\merged\AtsFastReversal-signals.json ^
    --strategy fast --split 20261015 ^
    --trades C:\Invest\logs\merged\AtsFastReversal-merged.csv ^
    --out C:\Invest\analysis\fast_2026-12
```

Slow, signals only, split at the median date:
```
python analyze_reversal_signals_v2.py AtsSlowReversal-signals.json --strategy slow --out slow_run
```

Use the **same `--split` date** across runs you want to compare. Otherwise the train and test numbers aren't comparable.

---

## What it does, step by step

### 1. Loading and cleaning the signals (`load`)

Each record in the JSON is one signal bar. A record is **kept** only if all of these hold:

- `complete` is true, i.e. all 20 forward closes exist;
- `signal` is exactly **+1 or −1**. Other values came from a builder bug in older JSON files; with the fixed `build_signals.py` this filter changes nothing;
- flags C1, C2 and C4 are all 1, i.e. it's a real basic setup.

Duplicates by (symbol, date, bar, interval, direction) are dropped.

**Forward returns are rebuilt from the closes**, not taken from the stored `fwd_ret_atr`:

```
r_k = sg × (close[k] − entry_close) / atr        k = 1..20
sg  = +1 for long, −1 for short
```

So `r_k` is always "ATR units gained in the trade's direction after k bars". `atr` is the indicator's `AvgATR` on the signal bar.

**Aligned indicator values.** Each one is multiplied by `sg`, so "good for the trade" is always positive:

| Name | Meaning |
|---|---|
| `S` | CVDSpeedPct × sg |
| `Dl` | CVDDeltaPct × sg |
| `A0`, `A1` | CVDAcelPct and the previous bar's CVDAcelPct, × sg |
| `M` | max(A0, A1), which is what C10 tests |
| `P` | PipSpeed × sg |

**Outcome measures, one per signal:**

| Column | Definition | What it tells you |
|---|---|---|
| `mfe20` | best `r_k` over the 20 bars | how far it went in your favour |
| `mae20` | worst `r_k` over the 20 bars | how far it went against you |
| `oracle` | best `r_k` reached **before** any close at or below −1.5 ATR | the most a perfect exit could have made with the 1.5-ATR stop, i.e. the ceiling for exits |
| `stopped` | did any close hit −1.5 ATR within 20 bars? | stop-out rate |
| `sim` | fixed exit on closes: +2 ATR target, −1.5 ATR stop, otherwise the bar-20 close | a simple, realistic result to check against |
| `adj10`, `adj20` | `r10` / `r20` minus that day's average move of all signals | removes the market's direction that day |

### 2. Train/test split

Each signal is labelled `train` if its date is before `--split`, otherwise `test`. Filters are chosen by looking at train; test is the check. A rule that only works on train is probably overfitted.

### 3. Flag checks (`check_flags`)

These compare the **logged flags** with what they **should** be, given the logged values. Each number is the share of signals where the two agree, so **1.000 means the flag computes exactly that rule.**

| Check | What it detects |
|---|---|
| `C6 == S>=10 / 20 / 30 / 40` | which Speed limit C6 really uses: the one showing 1.000 |
| `C13 aligned (long/short)` | does C13 equal `aligned Delta >= limit`? Must be 1.000 on **both** sides |
| `C13 raw>=lim (long/short)` | matches the old bug, where shorts weren't mirrored |
| `share CVD logged as exactly 0` | setups logged before the CVD values existed (tick-1 zeros) |
| `C10 == max(A0,A1)>=accel` | C10 uses the current and previous bar's Accel |

**Example from the December Fast run**, which found two bugs:
```
  C6 == S>=20: 0.875
  C6 == S>=40: 1.000          <- C6 was still using Speed 40, not 20
  C13 aligned (long): 1.000
  C13 aligned (short): 0.095  <- short C13 was wrong
  share CVD logged as exactly 0: 0.476   <- half the setups logged at tick 1 with zeros
```

**After the indicator fixes**, you should see `C6 == S>=20: 1.000`, `C13 aligned` at 1.000 on both sides, and a small share of zeros.

### 4. Rule table (`rules` → `rule_table` → `rules.csv`)

For each candidate rule, side (long/short) and period (train/test/all), it reports:

| Column | Meaning |
|---|---|
| `n`, `per_day` | number of signals, and signals per trading day in that period |
| `mfe`, `mae` | average best and worst close (ATR) |
| `oracle`, `oracle_lo`, `oracle_hi` | average oracle and its 95% confidence interval |
| `stop_rate` | share stopped at −1.5 ATR within 20 bars |
| `sim`, `sim_lo`, `sim_hi` | average fixed-exit result and its 95% CI |
| `adj10` | average 10-bar move after removing the day's market drift |

The rules tested are:

- **All setups**: the baseline. Every other rule is judged by how much it improves on this.
- **Current rule C8 C11 C10 C13(fixed)**: rebuilt from the `LIMITS` dictionary at the top of the script.
- **Delta and Speed filters**: `Dl>=10`, `Dl>=20`, `S>=20`, and combinations of the two.
- **Delta plus one extra gate**: `Dl>=10 +C8`, `+C11`, `+C10`, showing whether each gate adds anything on top of Delta.

**Confidence intervals** are a bootstrap over **days**: whole days are resampled 2,000 times. Signals on the same day move together, so resampling single signals would give intervals that are too narrow. With fewer than 8 signals, the CI is left blank.

**Example rows** (December Fast run):
```
            rule   dir split    n per_day  oracle  stop_rate   sim  sim_lo  sim_hi
      All setups  long  test  876   29.20    1.70       0.60 -0.00   -0.15    0.14
  Dl>=20 & S>=20  long train  ...           ...               0.62
  Dl>=20 & S>=20  long  test   99    3.30    2.25       0.57  0.08   -0.20    0.43
  Dl>=20 & S>=20 short  test   88    2.93    2.26       0.51  0.27   -0.15    0.67
```
How to read it: the filter lifts the oracle from 1.70 to about 2.25 ATR on test, so the entries are better. But the fixed-exit result on test is +0.08 to +0.27, with intervals that include 0, so the edge isn't proven with this simple exit. The gap between the oracle and `sim` is what better exits could capture.

### 5. Plateau grid (`plateau.csv`)

This is oracle and `sim` for every combination of `Dl >= {none, 0, 10, 20, 30}` and `S >= {none, 0, 10, 20, 30, 40}`, by side and period. Use it to check a chosen limit sits on a **broad plateau**, where its neighbours give similar results, rather than on a lone peak, which is usually noise.

```
 dir split  Dl_min  S_min    n  oracle   sim
long  test     NaN    NaN  876    1.70 -0.00
long  test     NaN   10.0  298    2.02  0.10
long  test     NaN   20.0  221    2.09  0.09
long  test     NaN   30.0  158    1.99  0.07
long  test    10.0    NaN  239    2.15  0.08
```

### 6. Scored signals (`signals_scored.csv`)

This has one row per kept signal: all indicators, flags, aligned values and outcome measures, with the 20 individual returns left out. Open it in Excel or pandas to look into any question the tables don't cover.

### 7. Trade summary (`--trades`, `trades_summary.csv`)

From the merged trades CSV, it uses `Symbol`, `EntryDate`, `EntryName`, `ExitName`, `Shares`, `Profit/Loss` and `ind_AvgATR`:

```
R = Profit/Loss / (Shares × ind_AvgATR)        result per share, in ATR units
side = long if EntryName starts with "L", else short
```

It prints, and saves for each side, `n`, `net`, `avg`, `win`, `avgR` and a day-clustered CI for `avgR`. It prints, but doesn't save, a breakdown by `ExitName`.

**Example** (December Fast run):
```
 side   n     net   avg  win  avgR  R_lo  R_hi
 long  58 -228.11 -3.93 0.28 -0.50 -0.85 -0.09
short  53  -70.20 -1.32 0.28 -0.09 -0.59  0.35
 side   ExitName  count     sum  mean
 long     LX_CVD     12  199.07 16.59
short     SX_CVD      1   12.40 12.40   <- 12 vs 1: led to finding the short CVD-exit order bug
```

---

## Outputs

| File | Contents |
|---|---|
| `rules.csv` | full rule table, including the `all` period |
| `plateau.csv` | Delta × Speed grid |
| `signals_scored.csv` | one row per signal with every measure |
| `trades_summary.csv` | trade summary by side (only with `--trades`) |

The console also shows the signal count, the date range, the split date, the flag checks, and the train/test rule table.

---

## Limits to keep in mind

- **Closes only.** `mfe`, `mae`, `oracle` and `sim` use bar closes, so intrabar highs and lows are missed. Real stops and targets fill earlier, and real MAE is worse than shown. If the JSON ever gets `fwd_high`/`fwd_low`, swap them in (see the TODO in `load`).
- **`LIMITS` is fixed in the code.** The "current rule" row and the C13/C10 checks use the limits at the top of the script. When you change limits in the indicator, update them here too; otherwise that row describes an old rule. The C6 check is unaffected because it tests 10/20/30/40 every time.
- **Required fields.** The JSON must carry `flags` C1, C2, C4, C6, C10 and C13, and `indicators` CVDSpeedPct, CVDDeltaPct, CVDAcelPct, CVDAcelPct_1, PipSpeed, ATRsFromHma and AvgATR. A signal with `atr` = 0 would give infinite returns.
- **The trade summary is not filtered.** It counts every row in the merged CSV, including another strategy's trades on the same chart and re-entries on the same signal. Fix these in the strategy (the `EntryName` filter and `TradedSignalBar`) rather than here. Exit counts reflect only the **final** exit of each position, because the trade log doesn't record partial exits.
- **R uses the indicator's ATR**, not the strategy's `ATR(36)`. The two are close but not identical.
- **Small samples and many tests.** With 2–8 signals per day per side, 95% intervals are wide, and testing many rules guarantees some lucky winners. Trust a filter only if it improves on the baseline in **both** train and test, and sits on a plateau.
- **Overlapping dates.** If a new run covers dates already used to choose a filter, those dates aren't a fair test. Keep a period that has never been looked at.

---

## Quick checklist after each run

1. Flag checks show **1.000** for the limits you intended, on both sides.
2. The share of CVD values logged as exactly 0 is small.
3. The "All setups" baseline is about oracle 1.7, `sim` about 0, stop rate about 60%. If it's far off, suspect the data before the strategy.
4. A candidate filter beats the baseline on **test**, not just train, with a `sim` CI that doesn't include 0 before you rely on it.
5. With trades: long and short exit counts make sense, and there's no lopsided exit type.
