#!/usr/bin/env python3
"""
ats_optuna_optimizer.py

Bayesian (Optuna/TPE) threshold optimization for AtsFastReversal /
AtsSlowReversal entry-filter parameters.

Why this instead of the grid sweep (ats_param_optimizer.py)?
  - The grid sweep tests parameters one or two at a time. Optuna can search
    ALL candidate parameters jointly in one search -- letting the optimizer
    discover a 3-, 4-, or 5-way combination gate, and deciding for itself
    which parameters to include (via a "none" choice per parameter) rather
    than requiring you to hand-pick which pairs to test.

How overfitting is controlled (read this before trusting the output):
  1. CHRONOLOGICAL TRAIN/TEST SPLIT. Trades are sorted by EntryDate. Optuna
     only ever sees the training window while searching. The recommended
     filter is then evaluated -- once -- on the held-out test window. The
     test-window numbers are the only numbers that mean anything; the
     training-window numbers are what Optuna was allowed to fit to, and
     will always look good by construction.
  2. MIN-N GUARD. Any candidate filter that drops the training subset below
     `--min-n` trades is rejected (heavily penalized) during the search.
  3. K-FOLD CROSS-VALIDATION WITHIN TRAINING DATA (optional, --cv-folds > 1).
     Instead of optimizing raw training expectancy (which a large enough
     search will always eventually overfit), the objective can average
     expectancy across K folds of the training data, which penalizes filters
     that only work on a lucky subset of the training window.

Entry-path stratification: if your strategy enters via
`(PatternEntryScore >= Min Or CVDEntryScore >= Min)`, pass
--min-pattern-score and --min-cvd-score to additionally search each
direction's pattern_only / cvd_only / both subsets independently -- a
parameter that matters for Pattern-triggered trades may not matter (or may
even point the other way) for CVD-triggered ones.

All CSV column names and shared helpers (Column enum, TradeDataLoader,
ColumnSelector, EntryPathAnalyzer) live in optimizer_constants.py. All the
core logic here is consolidated into the `BayesianThresholdOptimizer` class.

Usage:
    python ats_optuna_optimizer.py trades.csv
    python ats_optuna_optimizer.py trades.csv --n-trials 2000 --min-n 30
    python ats_optuna_optimizer.py trades.csv --test-fraction 0.3 --cv-folds 5
    python ats_optuna_optimizer.py trades.csv --params ind_FullDeltaATRs,ind_FullAngle,ind_ATRsFromHma
    python ats_optuna_optimizer.py trades.csv --output optuna_report.json
    python ats_optuna_optimizer.py trades.csv --min-pattern-score 3 --min-cvd-score 4

Requires: pandas, numpy, optuna
"""

import argparse
import json
import sys
from dataclasses import dataclass, asdict
from collections.abc import Callable, Iterator
from typing import Any

import numpy as np
import pandas as pd

try:
    import optuna
    optuna.logging.set_verbosity(optuna.logging.WARNING)
except ImportError:
    print("This script requires optuna: pip install optuna --break-system-packages", file=sys.stderr)
    raise

from log_schema import Column
from optimizer_constants import (
    PROFIT_HIT_COL, NON_PARAM_COLUMNS, TradeDataLoader, ColumnSelector, EntryPathAnalyzer,
    existing_file,
)
from settings import ConfigLoader


@dataclass
class FilterClause:
    """One threshold condition of a filter: `param` >= or <= `threshold`."""

    param: str
    direction: str   # "ge" or "le"
    threshold: float

    def __str__(self) -> str:
        sym = ">=" if self.direction == "ge" else "<="
        return f"{self.param}{sym}{self.threshold:g}"


@dataclass
class OptimizationResult:
    """Best filter found for one direction, with its train and held-out test performance."""

    direction_label: str          # "long" / "short"
    clauses: list[FilterClause]
    total_train_n: int             # full training window size (before any filter)
    total_test_n: int              # full held-out test window size (before any filter)
    train_n: int                   # trades matching the found filter, within training window
    train_expectancy: float
    train_hit_rate: float
    test_n: int                    # trades matching the found filter, within test window
    test_expectancy: float
    test_hit_rate: float
    test_total_pl: float
    baseline_train_expectancy: float
    baseline_test_expectancy: float
    n_trials_run: int
    warning: str | None = None


# ============================================================================
# BayesianThresholdOptimizer -- consolidates all the logic used to run the
# Optuna joint-parameter threshold search: the chronological train/test
# split, the objective (with optional k-fold cross-validation within
# training), the search itself, and entry-path stratification.
# ============================================================================
class BayesianThresholdOptimizer:
    """Optuna (TPE) search for a joint threshold filter over several parameters, judged on a held-out test window."""

    def __init__(self, min_n: int, n_trials: int, test_fraction: float, cv_folds: int, seed: int,
                 warm_start: bool = False) -> None:
        self.min_n = min_n
        self.n_trials = n_trials
        self.test_fraction = test_fraction
        self.cv_folds = cv_folds
        self.seed = seed
        self.warm_start = warm_start

    # ------------------------------------------------------------------
    # Data loading / column selection
    # ------------------------------------------------------------------
    @staticmethod
    def load_trades(csv_path: str) -> pd.DataFrame:
        """The merged trade CSV sorted by EntryDate (needed for the chronological split)."""
        return TradeDataLoader.load_trades(csv_path, sort_by_entry_date=True)

    @staticmethod
    def split_by_direction(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
        """(long trades, short trades), each reset-indexed."""
        return TradeDataLoader.split_by_direction(df)

    @staticmethod
    def get_param_columns(df: pd.DataFrame, explicit: list[str] | None = None) -> list[str]:
        """`explicit` columns (validated) or the auto-detected continuous parameters."""
        return ColumnSelector.get_param_columns(df, explicit=explicit, non_param_columns=NON_PARAM_COLUMNS,
                                                 exclude_boolean_flags=True, min_unique=3)

    # ------------------------------------------------------------------
    # Train/test split & cross-validation folds
    # ------------------------------------------------------------------
    def chronological_split(self, d: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
        """(train, test): the last `test_fraction` of the (date-sorted) trades is the test window."""
        n = len(d)
        if self.test_fraction <= 0:
            # test_fraction=0 means "no held-out split -- use everything for
            # training." Previously this could silently reserve exactly 1
            # trade for testing, which meant any selective filter would
            # almost always match zero trades in that single-trade "test
            # window" and report a misleading ZERO-TRADES warning that looked
            # like a failed validation rather than what it actually was: no
            # validation was requested or performed.
            return d.reset_index(drop=True), d.iloc[0:0].reset_index(drop=True)
        n_test = max(1, int(round(n * self.test_fraction)))
        n_train = n - n_test
        return d.iloc[:n_train].reset_index(drop=True), d.iloc[n_train:].reset_index(drop=True)

    @staticmethod
    def kfold_indices(n: int, k: int, seed: int) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        """(train indices, validation indices) for each of `k` shuffled folds of range(n)."""
        rng = np.random.RandomState(seed)
        idx = np.arange(n)
        rng.shuffle(idx)
        folds = np.array_split(idx, k)
        for i in range(k):
            val_idx = folds[i]
            train_idx = np.concatenate([folds[j] for j in range(k) if j != i])
            yield train_idx, val_idx

    @staticmethod
    def apply_clauses(d: pd.DataFrame, clauses: list[FilterClause]) -> pd.Series:
        """Boolean mask of the trades that pass every clause."""
        mask = pd.Series(True, index=d.index)
        for c in clauses:
            col = d[c.param]
            mask &= (col >= c.threshold) if c.direction == "ge" else (col <= c.threshold)
        return mask

    # ------------------------------------------------------------------
    # Optuna objective & search
    # ------------------------------------------------------------------
    @staticmethod
    def searchable_param_data(train_df: pd.DataFrame,
                              params: list[str]) -> tuple[dict[str, np.ndarray], dict[str, tuple[float, float]]]:
        """({param: values}, {param: (min, max)}) for the params with at least two distinct finite values."""
        param_arrays = {}
        param_ranges = {}
        for param in params:
            values = train_df[param].to_numpy(dtype=float)
            finite_values = values[np.isfinite(values)]
            if finite_values.size == 0:
                continue
            lo, hi = float(finite_values.min()), float(finite_values.max())
            if lo == hi:
                continue
            param_arrays[param] = values
            param_ranges[param] = (lo, hi)
        return param_arrays, param_ranges

    def make_objective(self, train_df: pd.DataFrame, params: list[str]) -> Callable[[optuna.Trial], float]:
        """Optuna objective: training expectancy of the trial's filter (mean over folds when cv_folds > 1)."""
        pl = train_df[Column.PROFIT_LOSS.value].to_numpy(dtype=float)
        param_arrays, param_ranges = self.searchable_param_data(train_df, params)
        searchable_params = list(param_ranges)
        n = len(train_df)

        fold_splits = list(self.kfold_indices(n, self.cv_folds, self.seed)) if self.cv_folds > 1 else None

        def build_mask(trial: optuna.Trial, idx: np.ndarray | None = None) -> np.ndarray:
            """Mask of the trial's filter over the training rows (restricted to `idx` when given)."""
            if idx is None:
                mask = np.ones(n, dtype=bool)
            else:
                mask = np.zeros(n, dtype=bool)
                mask[idx] = True
            for p in searchable_params:
                choice = trial.suggest_categorical(f"{p}__dir", ["none", "ge", "le"])
                if choice == "none":
                    continue
                lo, hi = param_ranges[p]
                thresh = trial.suggest_float(f"{p}__thresh", lo, hi)
                vals = param_arrays[p]
                if choice == "ge":
                    mask &= (vals >= thresh)
                else:
                    mask &= (vals <= thresh)
            return mask

        def objective(trial: optuna.Trial) -> float:
            """Expectancy to maximise; heavily penalised when fewer than min_n trades pass."""
            if fold_splits is None:
                mask = build_mask(trial)
                cnt = int(mask.sum())
                if cnt < self.min_n:
                    return -1_000_000.0 + cnt  # steer search toward feasible region
                return float(pl[mask].mean())
            else:
                # Build the mask ONCE against the full training set using the trial's
                # suggested thresholds, then evaluate expectancy fold-by-fold so the
                # same filter has to work across multiple slices of the training data,
                # not just the training set as a whole.
                full_mask = build_mask(trial)
                fold_expectancies = []
                for train_idx, val_idx in fold_splits:
                    val_mask = full_mask[val_idx]
                    cnt = int(val_mask.sum())
                    if cnt < max(5, self.min_n // self.cv_folds):
                        return -1_000_000.0 + cnt
                    fold_expectancies.append(float(pl[val_idx][val_mask].mean()))
                return float(np.mean(fold_expectancies))

        return objective

    @staticmethod
    def clauses_from_trial(trial_params: dict[str, Any], params: list[str]) -> list[FilterClause]:
        """The FilterClauses a finished trial chose (parameters set to 'none' are left out)."""
        clauses = []
        for p in params:
            choice = trial_params.get(f"{p}__dir")
            if choice in (None, "none"):
                continue
            thresh = trial_params.get(f"{p}__thresh")
            if thresh is None:
                continue
            clauses.append(FilterClause(param=p, direction=choice, threshold=float(thresh)))
        return clauses

    def optimize_direction(self, df: pd.DataFrame, label: str, params: list[str],
                            seed_offset: int = 0) -> OptimizationResult:
        """Search the best filter on the training window and evaluate it on the test window. O(n_trials * n)."""
        train_df, test_df = self.chronological_split(df)
        baseline_train_exp = float(train_df[Column.PROFIT_LOSS.value].mean()) if len(train_df) else float("nan")
        baseline_test_exp = float(test_df[Column.PROFIT_LOSS.value].mean()) if len(test_df) else float("nan")

        if len(train_df) < self.min_n:
            return OptimizationResult(
                direction_label=label, clauses=[], total_train_n=len(train_df), total_test_n=len(test_df),
                train_n=len(train_df),
                train_expectancy=baseline_train_exp,
                train_hit_rate=float(train_df[PROFIT_HIT_COL].mean()) if len(train_df) else float("nan"),
                test_n=len(test_df), test_expectancy=baseline_test_exp,
                test_hit_rate=float(test_df[PROFIT_HIT_COL].mean()) if len(test_df) else float("nan"),
                test_total_pl=float(test_df[Column.PROFIT_LOSS.value].sum()) if len(test_df) else 0.0,
                baseline_train_expectancy=baseline_train_exp, baseline_test_expectancy=baseline_test_exp,
                n_trials_run=0, warning=f"Training set ({len(train_df)}) is smaller than --min-n ({self.min_n}); skipped optimization.",
            )

        objective = self.make_objective(train_df, params)
        sampler = optuna.samplers.TPESampler(seed=self.seed + seed_offset)
        study = optuna.create_study(direction="maximize", sampler=sampler)

        if self.warm_start:
            print(f"   [Warm Start] Loading historical rows to seed the {label} study...")
            param_arrays, param_ranges = self.searchable_param_data(train_df, params)
            for idx, row in train_df.iterrows():
                trial_params = {}
                trial_distributions = {}
                for p in param_ranges:
                    val = float(row[p])
                    if not np.isfinite(val):
                        trial_params[f"{p}__dir"] = "none"
                    else:
                        trial_params[f"{p}__dir"] = "ge" if idx % 2 == 0 else "le"
                        trial_params[f"{p}__thresh"] = val
                        lo, hi = param_ranges[p]
                        trial_distributions[f"{p}__thresh"] = optuna.distributions.FloatDistribution(lo, hi)
                    trial_distributions[f"{p}__dir"] = optuna.distributions.CategoricalDistribution(["none", "ge", "le"])
                try:
                    historical_trial = optuna.trial.create_trial(
                        params=trial_params,
                        distributions=trial_distributions,
                        value=float(row[Column.PROFIT_LOSS.value]),
                    )
                    study.add_trial(historical_trial)
                except ValueError:
                    continue

        study.optimize(objective, n_trials=self.n_trials, show_progress_bar=False)

        clauses = self.clauses_from_trial(study.best_trial.params, params)

        train_mask = self.apply_clauses(train_df, clauses)
        train_n = int(train_mask.sum())
        train_exp = float(train_df.loc[train_mask, Column.PROFIT_LOSS.value].mean()) if train_n else float("nan")
        train_hit = float(train_df.loc[train_mask, PROFIT_HIT_COL].mean()) if train_n else float("nan")

        warning = None
        if len(test_df) == 0:
            test_n, test_exp, test_hit, test_pl = 0, float("nan"), float("nan"), 0.0
            warning = "No held-out test data available (test_fraction too small or dataset too small)."
        else:
            test_mask = self.apply_clauses(test_df, clauses)
            test_n = int(test_mask.sum())
            if test_n == 0:
                test_exp, test_hit, test_pl = float("nan"), float("nan"), 0.0
                warning = "Filter matched ZERO trades in the held-out test window -- cannot confirm this filter."
            else:
                test_exp = float(test_df.loc[test_mask, Column.PROFIT_LOSS.value].mean())
                test_hit = float(test_df.loc[test_mask, PROFIT_HIT_COL].mean())
                test_pl = float(test_df.loc[test_mask, Column.PROFIT_LOSS.value].sum())
                if test_n < self.min_n:
                    warning = f"Held-out test subset only has {test_n} trades (< --min-n {self.min_n}) -- low confidence."

        return OptimizationResult(
            direction_label=label, clauses=clauses, total_train_n=len(train_df), total_test_n=len(test_df),
            train_n=train_n, train_expectancy=train_exp,
            train_hit_rate=train_hit, test_n=test_n, test_expectancy=test_exp, test_hit_rate=test_hit,
            test_total_pl=test_pl, baseline_train_expectancy=baseline_train_exp,
            baseline_test_expectancy=baseline_test_exp, n_trials_run=self.n_trials, warning=warning,
        )

    # ------------------------------------------------------------------
    # Result formatting
    # ------------------------------------------------------------------
    def print_result(self, r: OptimizationResult) -> None:
        """Prints one direction's result next to its baseline."""
        print(f"\n{'='*72}")
        print(f" {r.direction_label.upper()}")
        print(f"{'='*72}")
        print(f"Training window: {r.total_train_n} trades total, baseline_expectancy=${r.baseline_train_expectancy:.2f}")
        print(f"Test window (held-out, never seen by optimizer): {r.total_test_n} trades total, "
              f"baseline_expectancy=${r.baseline_test_expectancy:.2f}")

        if r.n_trials_run == 0:
            print(f"\n  SKIPPED: {r.warning}")
            return

        if not r.clauses:
            print("\n  Optuna found no filter that beat baseline expectancy -- "
                  "recommendation is to leave parameters unfiltered for this direction.")
            return

        print(f"\nOptuna-found filter ({r.n_trials_run} trials searched):")
        for c in r.clauses:
            print(f"    {c}")

        print(f"\n  TRAIN performance (subset matching the filter, within the {r.total_train_n}-trade training window):")
        print(f"    n={r.train_n}  hit_rate={r.train_hit_rate:.1%}  expectancy=${r.train_expectancy:.2f}/trade")

        print(f"\n  >>> TEST performance (subset matching the filter, within the {r.total_test_n}-trade "
              f"held-out window -- the only trustworthy number) <<<")
        if r.test_n == 0:
            print(f"    n=0 -- filter never fired in the test window. Cannot confirm.")
        else:
            confidence = "OK" if r.test_n >= self.min_n else f"LOW CONFIDENCE (n={r.test_n} < min-n={self.min_n})"
            print(f"    n={r.test_n}  hit_rate={r.test_hit_rate:.1%}  expectancy=${r.test_expectancy:.2f}/trade  "
                  f"total_pl=${r.test_total_pl:.2f}  [{confidence}]")
            train_test_gap = r.train_expectancy - r.test_expectancy
            if train_test_gap > 0.5 * abs(r.train_expectancy) and r.train_expectancy > 0:
                print(f"    NOTE: expectancy dropped substantially from train to test "
                      f"(${r.train_expectancy:.2f} -> ${r.test_expectancy:.2f}). This is a sign "
                      f"of overfitting to the training window -- treat this filter with skepticism.")

        if r.warning:
            print(f"\n  WARNING: {r.warning}")


def main() -> None:
    """Run the Bayesian threshold search on one merged trade CSV and print / write the report."""
    config = ConfigLoader.load_or_exit()
    settings = config.optimizer
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv_path", type=existing_file, help="Path to the merged trade CSV")
    ap.add_argument("--min-n", type=int, default=settings.min_n,
                    help=f"Minimum trades required in any filtered subset (default {settings.min_n})")
    ap.add_argument("--n-trials", type=int, default=settings.optuna.n_trials,
                    help=f"Number of Optuna trials per direction (default {settings.optuna.n_trials})")
    ap.add_argument("--test-fraction", type=float, default=settings.test_fraction,
                    help=f"Fraction of trades (chronologically last) held out as the test set "
                         f"(default {settings.test_fraction})")
    ap.add_argument("--cv-folds", type=int, default=settings.optuna.cv_folds,
                    help=f"If > 1, cross-validate the objective across this many folds of the "
                         f"training data instead of using raw training expectancy "
                         f"(default {settings.optuna.cv_folds}; 1 = off)")
    ap.add_argument("--params", default=None,
                    help="Comma-separated list of parameter columns to search over "
                         "(default: auto-detect all numeric ind_* columns)")
    ap.add_argument("--direction", choices=["long", "short"], default=None,
                    help="Restrict optimization to only long or short trades (default: optimize both directions)")
    ap.add_argument("--seed", type=int, default=settings.seed,
                    help=f"Random seed for reproducibility (default {settings.seed})")
    ap.add_argument("--warm-start", action="store_true",
                    help="Seed the Optuna study with historical trade rows as warm-start trials (LLM/agentic use case)")
    ap.add_argument("--output", default=None, help="Optional path to write the full JSON report")
    EntryPathAnalyzer.add_cli_args(ap)
    ConfigLoader.add_env_argument(ap)
    args = ap.parse_args()

    opt = BayesianThresholdOptimizer(min_n=args.min_n, n_trials=args.n_trials,
                                      test_fraction=args.test_fraction, cv_folds=args.cv_folds, seed=args.seed,
                                      warm_start=args.warm_start)

    df = opt.load_trades(args.csv_path)
    explicit_params = [p.strip() for p in args.params.split(",")] if args.params else None
    if explicit_params is None:
        strategy = config.strategy_for_file(args.csv_path)
        if strategy:
            explicit_params = config.param_columns(strategy)
    params = opt.get_param_columns(df, explicit_params)

    long_df, short_df = opt.split_by_direction(df)
    selected_directions = [("long", long_df), ("short", short_df)]
    if args.direction:
        selected_directions = [(args.direction, long_df if args.direction == "long" else short_df)]

    print(f"Loaded {len(df)} trades from {args.csv_path}")
    print(f"  Long: {len(long_df)}   Short: {len(short_df)}")
    if args.direction:
        print(f"  Direction filter: {args.direction.upper()} only")
    print(f"  Searching over {len(params)} parameters: {params}")
    print(f"  Train/test split: {1-args.test_fraction:.0%}/{args.test_fraction:.0%} chronological, "
          f"{args.n_trials} trials, cv_folds={args.cv_folds}")

    path_cfg = EntryPathAnalyzer.resolve_entry_path_config(df, args.pattern_score_col, args.cvd_score_col,
                                                            args.min_pattern_score, args.min_cvd_score)
    if path_cfg:
        print(f"  Entry-path stratification ON: pattern_col={path_cfg['pattern_col']} "
              f"(>= {path_cfg['min_pattern']}), cvd_col={path_cfg['cvd_col']} (>= {path_cfg['min_cvd']})")

    def run_one(sub_df: pd.DataFrame, label: str, seed_offset: int, use_params: list[str]) -> OptimizationResult:
        """Optimize and print one subset of trades."""
        r = opt.optimize_direction(sub_df, label, use_params, seed_offset)
        opt.print_result(r)
        return r

    results = {}
    for idx, (direction_label, direction_df) in enumerate(selected_directions):
        results[direction_label] = run_one(direction_df, direction_label, idx, params)

    by_entry_path = {}
    if path_cfg:
        print(f"\n{'#'*72}")
        print(" ENTRY-PATH BREAKDOWN")
        print(f"{'#'*72}")
        seed_offset = len(selected_directions) + 1
        for direction_label, direction_df in selected_directions:
            path_series = EntryPathAnalyzer.compute_entry_path(direction_df, path_cfg["pattern_col"], path_cfg["cvd_col"],
                                                                path_cfg["min_pattern"], path_cfg["min_cvd"])
            by_entry_path[direction_label] = {}
            for path_name in ["pattern_only", "cvd_only", "both", "neither"]:
                sub = direction_df[path_series == path_name].reset_index(drop=True)
                if path_name == "neither" and len(sub) == 0:
                    continue
                sub_label = f"{direction_label} ({path_name})"
                if len(sub) == 0:
                    print(f"\n{'='*72}\n {sub_label.upper()}\n{'='*72}\n  n=0 -- no trades in this bucket.")
                    continue
                r = run_one(sub, sub_label, seed_offset, params)
                by_entry_path[direction_label][path_name] = r
                seed_offset += 1

    print(f"\n{'='*72}")
    print(" SUMMARY")
    print(f"{'='*72}")
    print("Only the TEST-window numbers above should inform any parameter change.")
    print("If a filter's test expectancy is close to or below its train expectancy drop-off,")
    print("or the test warning flags low confidence / zero matches, treat it as unconfirmed")
    print("and gather more data before changing the live strategy's parameters.")
    if path_cfg:
        print("If the best filter/threshold differs between pattern_only and cvd_only for the")
        print("same direction, that's a real reason to tune those two entry paths separately")
        print("rather than share one parameter set across both.")

    if args.output:
        report = {
            "csv_path": args.csv_path,
            "direction": args.direction,
            "min_n": args.min_n,
            "n_trials": args.n_trials,
            "test_fraction": args.test_fraction,
            "cv_folds": args.cv_folds,
            "warm_start": args.warm_start,
        }
        for direction_label, result in results.items():
            report[direction_label] = {**asdict(result), "clauses": [str(c) for c in result.clauses]}
        if path_cfg:
            report["entry_path_config"] = path_cfg
            report["by_entry_path"] = {
                direction: {
                    path_name: {**asdict(r), "clauses": [str(c) for c in r.clauses]}
                    for path_name, r in paths.items()
                }
                for direction, paths in by_entry_path.items()
            }
        with open(args.output, "w") as f:
            json.dump(report, f, indent=2, default=float)
        print(f"\nFull JSON report written to {args.output}")


if __name__ == "__main__":
    main()
