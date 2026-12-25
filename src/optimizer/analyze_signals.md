# analyze_signals.py

Analyses the signals of **AtsFastReversal**, **AtsSlowReversal** or **AtsTrendAcceleration** straight from the indicator logs. It answers four questions:

1. **Are the logs right?** Do the logged flags match the limits, and how many setups have no CVD values?
2. **Which entry limits add value?** Every rule is compared with the baseline of all setups.
3. **Does it still pay after costs, and on which bar interval?**
4. **How did the actual trades do?** Optional, needs the merged trades file.

It never changes an input file.

---

## Daily use

Run it after the close, when the day's logs are complete. **No `--split` is needed.** `optimize.bat` runs it for all three strategies.

```
C:\Invest\repo\fin_utils\.venv\Scripts\python.exe C:\Invest\repo\fin_utils\src\optimizer\analyze_signals.py --strategy AtsFastReversal --extra-dir 1222
C:\Invest\repo\fin_utils\.venv\Scripts\python.exe C:\Invest\repo\fin_utils\src\optimizer\analyze_signals.py --strategy AtsSlowReversal --extra-dir 1222
C:\Invest\repo\fin_utils\.venv\Scripts\python.exe C:\Invest\repo\fin_utils\src\optimizer\analyze_signals.py --strategy AtsTrendAcceleration --extra-dir 1222
```

The log and output folders come from `[paths]` in `src\optimizer\config\config.toml`, the same as for `merge_trades.py`: the logs are read from `log_ind_dir` (`C:\Invest\logs\ind`) and the results go to `out_dir` (`C:\Invest\logs\merged`). Give `--logs DIR` or `--out DIR` only to use other folders for one run.

### Before you run it

1. **Update `--extra-dir`.** The script reads the logs directly in `C:\Invest\logs\ind`, plus the folders you list. When you move a day into its own folder, add that folder: `--extra-dir 1222 1223`.
2. **Check that the params files are in `C:\Invest\logs\ind`**, not only in the archived folder:
   - `AtsFastReversal-ind-params.csv`
   - `AtsSlowReversal-ind-params.csv`
   - `AtsTrendAcceleration-ind-params.csv`

   If one is missing and the settings haven't changed, copy it from the latest day's folder. See [Missing params file](#missing-params-file).

### After you run it

Look at the first lines on the screen:

```
48 AtsFastReversal log files in C:\Invest\logs\ind\1222
48 AtsFastReversal log files in C:\Invest\logs\ind
... setups read, ... with all 20 forward bars, ... days, 20260901..20261224, split at ...
```

| Check | What you want |
|---|---|
| Folders | every folder you listed, with a file count above 0 |
| Last date | today's date |
| `WARNING ... no params file` | should not appear |
| `C6 == ...`, `C13 == ...`, `C9`/`C10 == ...` | close to 1.000 |
| `entry rule rebuilt == SignalSent fired` | close to 1.000 |
| `share CVD missing` | small for live days, much higher for replayed history |

Then open `<Strategy>-by_interval.csv` and compare `sim_net` for 10 and 20 ticks.

**Don't change limits because of one day.** A single day has too few signals.

---

## Do I need `--split`?

**Not for the daily run.** Without it, the script puts the first half of the days in `train` and the second half in `test`.

| File | Affected by the split? |
|---|---|
| `by_interval.csv` | No, it uses all days |
| `trades_summary.csv`, `trades_scored.csv` | No |
| `rules.csv` | Only the `train` and `test` rows. The `all` rows don't change |
| `plateau.csv`, `cvd_grid.csv` | Yes |
| `signals_scored.csv` | Only its `split` column |

**Use a fixed `--split` when you choose limits or compare two runs.** The automatic date moves as you add days, so the train and test numbers of two runs aren't comparable. For example:

```
... analyze_signals.py --strategy AtsTrendAcceleration --split 20261005 --extra-dir 1222
```

Don't split at the latest day (such as `--split 20261223`). That leaves only one day for the test.

---

## Adding the actual trades

Run `merge_trades.py` and `merge_trade_and_orders.py` first, then add `--trades` and `--legs`:

```
C:\Invest\repo\fin_utils\.venv\Scripts\python.exe C:\Invest\repo\fin_utils\src\optimizer\analyze_signals.py --strategy AtsTrendAcceleration --extra-dir 1222 --trades C:\Invest\logs\merged\AtsTrendAcceleration-merged.csv --legs C:\Invest\logs\merged\AtsTrendAcceleration-legs.csv
```

The last lines show `Trades matched to a signal: X of Y`. X should be close to Y. If it isn't, the logs and the trades cover different days.

---

## Options

| Option | Meaning | Default |
|---|---|---|
| `--logs DIR` | indicator log folder. Not allowed together with a signals JSON | `[paths] log_ind_dir` (`C:\Invest\logs\ind`) when no signals JSON is given |
| `--strategy NAME` | `AtsFastReversal`, `AtsSlowReversal` or `AtsTrendAcceleration` | required |
| `--out DIR` | output folder. **Files from the last run are overwritten** | `[paths] out_dir` (`C:\Invest\logs\merged`) |
| `--env NAME` | `dev` or `prod`: loads `config.<env>.toml` over `config.toml` | `ATS_ENV`, else `dev` |
| `--extra-dir X [Y ...]` | more log folders: a full path or a folder name | none |
| `--split YYYYMMDD` | first test day | the middle day |
| `--trades FILE [FILE ...]` | merged trades file(s) | none |
| `--legs FILE [FILE ...]` | legs file(s), for a breakdown by exit | none |
| `--equity` | position size for the cost estimate | `20000` (`[reports.analyze_signals]`) |
| `--slippage` | slippage in dollars per share **and per side** | `0.01` (`[reports.analyze_signals]`) |
| `--sim-target`, `--sim-stop` | simple exit, in ATR | `2`, `1.5` (`[reports.analyze_signals]`) |
| `--horizon` | bars followed after each signal; the logs only guarantee 20 | `20` (`[signals] horizon`) |
| `-r` | also read **every** folder under `--logs` | off |

`--extra-dir 1222` looks in `C:\Invest\logs\ind\1222`, then `C:\Invest\logs\1222\ind`, then `C:\Invest\logs\1222`. If none has logs for that strategy, the run stops and lists them.

**Avoid `-r` for the daily run.** It also reads old folders such as `0716` or `1116`, which were made with other settings.

If the same chart and day are in two folders, they are counted once.

---

## Output files

All names start with the strategy, for example `AtsFastReversal-by_interval.csv`.

| File | Contents | Use it to |
|---|---|---|
| `by_interval.csv` | every rule for 10 and 20 ticks, long, short and both, after costs | see each day which interval and rule do best |
| `cvd_grid.csv` | every combination of CVDDelta, CVDSpeed and CVDAcel limits | choose CVD limits |
| `rules.csv` | every rule by side, for train, test and all | check that a filter holds on both halves |
| `plateau.csv` | Delta x Speed grid by side | check that neighbouring limits give similar results |
| `signals_scored.csv` | one row per setup with every value | look into anything else |
| `trades_summary.csv` | trades by side (only with `--trades`) | see what was actually made |
| `trades_scored.csv` | each trade with the values of its signal (only with `--trades`) | compare trades with their signals |

---

## What the columns mean

Results are in **ATR units**, in the trade's direction, so positive is good for longs and shorts.

| Column | Meaning |
|---|---|
| `n` | number of setups or signals |
| `r5`, `r10` | average move after 5 and 10 bars |
| `mfe`, `mae` | best and worst close over 20 bars |
| `mfe_hl`, `mae_hl` | the same, using bar highs and lows |
| `oracle` | best close before a 1.5 ATR stop: the most a perfect exit could make |
| `stop_rate` | share that closed at or below -1.5 ATR within 20 bars |
| `sim` | simple exit: +2 ATR target, -1.5 ATR stop, otherwise the close of bar 20. **Before costs** |
| `cost_atr` | estimated round-trip cost: IB commission, SEC fee and slippage |
| **`sim_net`** | `sim` minus `cost_atr`. **This is the number to judge by** |
| `sim_net_lo`, `sim_net_hi` | 95% range. If it includes 0, the result isn't proven |
| `adj10` | 10-bar move without that day's market direction |

In `signals_scored.csv`, `S`, `Dl`, `A0`, `A1` and `P` are Speed, Delta, Acceleration, the previous bar's Acceleration and PipSpeed, with the sign turned so that positive agrees with the trade. `M` is the larger of `A0` and `A1`.

### About the cost estimate

- It uses IB's standard rate of $0.005 a share, with a $1.00 minimum per order.
- Orders sent directly to NASDAQ cost $0.0075 a share, as in the 12/23 report. Until routing is changed to SMART, real costs are **higher** than shown for orders of more than about 133 shares.
- It assumes one entry and one exit. Each partial exit usually costs $1 or more extra.
- For zero slippage, use `--slippage 0`.

---

## What each strategy uses

| | Fast and Slow | TrendAcceleration |
|---|---|---|
| Basic setup | C1, C2, C4 | C2, C3, C7 |
| Acceleration flag | C10 | C9 |
| Entry rule | `C6 & C13` | `C8 & (C6 or C9) & C13` |
| "Old rule" row in the tables | yes | no |

C6 is Speed, C13 is Delta and C8 is PipSpeed. The rule and limits are read from the params file.

---

## Choosing limits

1. Use at least two weeks of days and a fixed `--split`.
2. In `cvd_grid.csv`, look at `sim_net_train` and ignore rows with a small `n_train`.
3. Keep a combination only if:
   - its neighbours are good too;
   - `sim_net_test` is also positive, with enough signals in `n_test`.
4. Paper trade it before relying on it.

The best row on the train days is usually partly luck, because hundreds of combinations are tried. Expect it to do worse on new days.

In `cvd_grid.csv`, `join` shows how Speed and Acceleration are combined:

| `join` | Meaning |
|---|---|
| `S` | Speed only |
| `S and A` | both must pass |
| `S or A` | either one is enough (TrendAcceleration's rule) |

---

## Problems and fixes

| Message or symptom | Cause and fix |
|---|---|
| New files don't appear in `merged` | The run stopped with an error, so the files you see are old. Read the last line on the screen |
| `invalid choice` | The strategy name is misspelled |
| `--extra-dir 1223: no ... indicator logs in any of` | The folder doesn't exist or has no logs for that strategy. Check the paths listed |
| `No ... indicator logs found under` | `--logs`, or `[paths] log_ind_dir` in `config.toml` when `--logs` isn't given, points to the wrong folder |
| `give either --logs DIR or a signals JSON, not both` | Remove one of them |
| `Invalid configuration (... problem(s))`, exit code 2 | `config.toml` (or `config.<env>.toml`, or an `ATS_*` variable) has an error. Every problem is listed |
| `WARNING ... no params file` | See below |
| Today's date is missing | No logs yet, or no setup with 20 bars after it |
| `rules.csv` has blank ranges | Fewer than 8 signals, or fewer than 5 days or symbol-days |

### Missing params file

Without a params file, the script uses the `fallback_limits` and `entry_rule` of `[strategies.<Name>]` in `config.toml`. For **AtsFastReversal** that fallback entry rule is the **old** one (`C8 & C11 & C10 & C13`), not the current `C6 & C13`.

This happened with the 12/23 logs: the params files were only in the `1222` folder. For Fast, it changes:
- the `Current rule` rows for that day;
- **all** of `cvd_grid.csv`, which follows the rule of the last row read.

`Signals fired (SignalSent)` is always right, because it comes from the log.

Slow and TrendAcceleration weren't affected, because their fallback limits match the current settings. They would be if you changed an input.

---

## Limits to keep in mind

- **`sim` uses bar closes.** It assumes you enter at the signal's close and leave exactly at the target or stop. Live results have been worse.
- **Signals can overlap.** Several signals from one move are counted separately, while the strategy can take only one. Real trade counts are lower.
- **Replayed and live days differ.** September to 12/4 was replayed. Judge live days separately when you have enough of them.
- **It doesn't test other exits.** `oracle` only shows how much room there is.

---

## Changes from the previous guide

- The script is now `analyze_signals.py`, and the strategy names are written in full instead of `fast` or `slow`.
- It reads the indicator logs directly. `build_signals.py` isn't needed for this step.
- AtsTrendAcceleration was added.
- Limits come from the params file instead of the code.
- Missing CVD values are treated as missing, not as zero.
- Costs were added: `cost_atr` and `sim_net`.
- `by_interval.csv`, `cvd_grid.csv` and `trades_scored.csv` are new.
- `--extra-dir` and `--legs` were added.
- File names now start with the strategy name.
- `--logs` and `--out` default to `[paths] log_ind_dir` and `out_dir` in `config.toml`, like the other scripts. Before, `--logs` was required and `--out` defaulted to a local `out` folder.
