#!/usr/bin/env python3
"""
ats_entryscore_weight_optimizer.py

Optimizes the per-component WEIGHTS (and the score cutoff) of the
AtsFastReversal / AtsSlowReversal EntryScore formula, with a CSV-compatible
component list for AtsTrendAcceleration. The strategy currently
splits entry evidence into two independently-weighted group scores:

    PatternEntryScore = IFF(C5, 1, 0)            // Speed flip
                       + IFF(C6 Or C10, 1, 0)     // There must be at least 1 CVD confirmation
                       + IFF(C14, 3, 0)           // bullish/bearish bar formation
                       + IFF(C15, 3, 0)           // bullish/bearish bar formation

    CVDEntryScore     = IFF(C6, 2, 0)             // CVDSpeedPct
                       + IFF(C10, 4, 0)           // CVD accel last 2 bars
                       + IFF(C13, 1, 0)           // CVDDeltaPct confirms
                       + IFF(C11, 2, 0)           // ATRsFromHma bar expansion

    C3  = PatternEntryScore >= MinPatternEntryScore
    C12 = CVDEntryScore     >= MinCVDEntryScore
    Entry: If (C3 Or C12) And C7 And C8 Then ...

This script searches for better weights AND a matching score threshold using
Optuna (TPE), using the SAME overfitting controls as ats_optuna_optimizer.py:

  1. CHRONOLOGICAL TRAIN/TEST SPLIT. Weights and threshold are only ever
     fit on the training window (earliest trades). They are then evaluated
     ONCE on the held-out test window. Only the test-window numbers should
     inform a live parameter change.
  2. MIN-N GUARD. Any weight/threshold combination that drops the training
     subset below --min-n trades is rejected during the search.
  3. Optional k-fold cross-validation within the training window (--cv-folds).
  4. MIN-THRESHOLD-FRAC GUARD. Prevents the search from "winning" with a
     near-zero threshold that just means "any single component fired" --
     a degenerate filter indistinguishable from no filter at all.

This is a DIFFERENT search problem than ats_optuna_optimizer.py, which finds
independent >=/<= thresholds on continuous columns. This script instead
searches a shared integer weight per binary component plus one score cutoff
-- the actual decision variables in your EntryScore formula.

All CSV column names are centralized in the shared `Column` enum
(optimizer_constants.py) rather than scattered as string literals or
duplicated per script, and all the core logic here is consolidated into
the `ParameterOptimizer` class.

Component columns default to the current PatternEntryScore/CVDEntryScore
formula above -- override with --components / --components-long /
--components-short if your column names or formula differ. Note the
"or" comparison type, needed for "C6 Or C10": format a component as
'Label:col1|col2:or' to OR two flag columns together.

Usage:
    python ats_entryscore_weight_optimizer.py trades.csv
    python ats_entryscore_weight_optimizer.py trades.csv --n-trials 3000 --min-n 20
    python ats_entryscore_weight_optimizer.py trades.csv --max-weight 3 --cv-folds 3
    python ats_entryscore_weight_optimizer.py trades.csv --output entryscore_report.json
    python ats_entryscore_weight_optimizer.py trades.csv --min-pattern-score 3 --min-cvd-score 4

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

from log_schema import Column, ComponentMode
from optimizer_constants import (
    PROFIT_HIT_COL, PATTERN_SCORE_COL_CANDIDATES, CVD_SCORE_COL_CANDIDATES,
    TradeDataLoader, EntryPathAnalyzer, existing_file,
)
from settings import ConfigLoader


type Component = tuple[str, str | tuple[str, str], str]
"""(label, column -- or (columnA, columnB) for mode "or" --, mode) of one EntryScore component."""

# Comparison modes: "flag" (nonzero), "gt0", "lt0", and "or" (either flag is nonzero).
COMPARISON_SYMBOLS = {ComponentMode.FLAG: "!=0", ComponentMode.GT0: ">0",
                      ComponentMode.LT0: "<0", ComponentMode.OR: "OR"}


@dataclass
class WeightResult:
    """Best EntryScore weights and threshold for one direction, with train / held-out test performance."""
    direction_label: str
    total_train_n: int
    total_test_n: int
    weights: dict[str, int]   # {label: weight}
    threshold: int
    max_possible_score: int
    train_n: int
    train_expectancy: float
    train_hit_rate: float
    test_n: int
    test_expectancy: float
    test_hit_rate: float
    test_total_pl: float
    baseline_train_expectancy: float   # equal-weight (all 1), best threshold, train
    baseline_test_expectancy: float    # same filter, evaluated on test
    equal_weight_best_threshold: int
    n_trials_run: int
    warning: str | None = None


# ============================================================================
# ParameterOptimizer -- consolidates all the logic used to compute the
# EntryScore weight/threshold optimization: loading data, parsing/building
# components, the chronological train/test split, the Optuna objective and
# search, entry-path stratification, and result formatting.
# ============================================================================
class ParameterOptimizer:
    """Optuna search for integer EntryScore weights per component plus the score threshold that best filters trades."""

    def __init__(self, min_n: int, n_trials: int, test_fraction: float, cv_folds: int,
                 max_weight: int, min_threshold_frac: float, seed: int) -> None:
        self.min_n = min_n
        self.n_trials = n_trials
        self.test_fraction = test_fraction
        self.cv_folds = cv_folds
        self.max_weight = max_weight
        self.min_threshold_frac = min_threshold_frac
        self.seed = seed

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------
    @staticmethod
    def load_trades(csv_path: str) -> pd.DataFrame:
        """The merged trade CSV sorted by EntryDate (needed for the chronological split)."""
        return TradeDataLoader.load_trades(csv_path, sort_by_entry_date=True)

    @staticmethod
    def split_by_direction(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
        """(long trades, short trades), each reset-indexed."""
        return TradeDataLoader.split_by_direction(df)

    # ------------------------------------------------------------------
    # Component parsing / matrix construction
    # ------------------------------------------------------------------
    @staticmethod
    def parse_components_arg(spec: str) -> list[Component]:
        """Parses a '--components'-style override string:
        'Label1:col1:flag,Label2:col2:gt0,Label3:col3:lt0,Label4:colA|colB:or'
        """
        comps = []
        for part in spec.split(","):
            label, col_spec, cmp = part.split(":")
            label = label.strip()
            if cmp == ComponentMode.OR:
                cols = tuple(c.strip() for c in col_spec.split("|"))
                if len(cols) != 2:
                    raise ValueError(f"'or' comparison requires exactly 2 columns separated by "
                                      f"'|' for component '{label}', got: {col_spec}")
                comps.append((label, cols, cmp))
            elif cmp in (ComponentMode.FLAG, ComponentMode.GT0, ComponentMode.LT0):
                comps.append((label, col_spec.strip(), cmp))
            else:
                raise ValueError(f"Unknown comparison '{cmp}' for component '{label}' "
                                  f"(use 'flag', 'gt0', 'lt0', or 'or')")
        return comps

    @staticmethod
    def component_columns(component: Component) -> tuple[str, ...]:
        """Returns the column(s) a component reads from, always as a tuple."""
        _, col, cmp = component
        return col if cmp == ComponentMode.OR else (col,)

    @staticmethod
    def build_component_matrix(df: pd.DataFrame, components: list[Component]) -> np.ndarray:
        """0/1 matrix, one column per component (shape trades x components). Raises ValueError for a missing column."""
        cols = []
        for label, col, cmp in components:
            if cmp == ComponentMode.OR:
                col1, col2 = col
                for c in (col1, col2):
                    if c not in df.columns:
                        raise ValueError(f"Component column '{c}' (for '{label}') not found in CSV.")
                vals = ((df[col1].fillna(0) != 0) | (df[col2].fillna(0) != 0)).astype(int).to_numpy()
            else:
                if col not in df.columns:
                    raise ValueError(f"Component column '{col}' (for '{label}') not found in CSV.")
                if cmp == ComponentMode.FLAG:
                    vals = (df[col].fillna(0) != 0).astype(int).to_numpy()
                elif cmp == ComponentMode.GT0:
                    vals = (df[col].fillna(0) > 0).astype(int).to_numpy()
                elif cmp == ComponentMode.LT0:
                    vals = (df[col].fillna(0) < 0).astype(int).to_numpy()
                else:
                    raise ValueError(f"Unknown comparison '{cmp}' for component '{label}'")
            cols.append(vals)
        return np.column_stack(cols)  # shape (n_trades, n_components)

    @staticmethod
    def print_components(components: list[Component], indent: str = "    ") -> None:
        """Prints one line per component: label, column(s) and comparison."""
        for label, col, cmp in components:
            col_str = " | ".join(col) if cmp == ComponentMode.OR else col
            print(f"{indent}{label:<38} <- {col_str} ({COMPARISON_SYMBOLS[cmp]})")

    # ------------------------------------------------------------------
    # Train/test split & cross-validation folds
    # ------------------------------------------------------------------
    def chronological_split(self, d: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
        """(train, test): the last `test_fraction` of the (date-sorted) trades is the test window."""
        n = len(d)
        if self.test_fraction <= 0:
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

    def best_equal_weight_threshold(self, comp_matrix: np.ndarray, pl: np.ndarray) -> tuple[float, int, int]:
        """Baseline: current formula (all weights = 1). Finds the best score
        cutoff for THIS baseline, so the optimized weights have a fair
        comparison point (not just compared against taking every trade).

        Returns (expectancy, threshold, trades); threshold 0 = no cutoff met min_n."""
        scores = comp_matrix.sum(axis=1)
        max_score = comp_matrix.shape[1]
        best = None
        for t in range(1, max_score + 1):
            mask = scores >= t
            n = int(mask.sum())
            if n < self.min_n:
                continue
            exp = float(pl[mask].mean())
            if best is None or exp > best[0]:
                best = (exp, t, n)
        if best is None:
            return float(pl.mean()), 0, len(pl)
        return best[0], best[1], best[2]

    # ------------------------------------------------------------------
    # Optuna objective & search
    # ------------------------------------------------------------------
    def make_objective(self, comp_matrix: np.ndarray, pl: np.ndarray,
                       n_components: int) -> Callable[[optuna.Trial], float]:
        """Optuna objective: expectancy of the trades whose weighted score reaches the trial's threshold."""
        n = len(pl)
        fold_splits = list(self.kfold_indices(n, self.cv_folds, self.seed)) if self.cv_folds > 1 else None

        def objective(trial: optuna.Trial) -> float:
            """Expectancy to maximise; heavily penalised for all-zero weights or fewer than min_n trades."""
            weights = np.array([trial.suggest_int(f"w_{i}", 0, self.max_weight) for i in range(n_components)])
            max_score = int(weights.sum())
            if max_score == 0:
                return -1_000_000.0
            # Constrain the threshold to at least min_threshold_frac of the max
            # achievable score. Without this, the search can "win" by picking a
            # near-zero threshold (e.g. 1 out of a possible 17) which just means
            # "any single component fired" -- a degenerate filter that matches
            # almost every trade and is indistinguishable from no filter at all,
            # regardless of what the weights are. That is not a real reweighting,
            # it's the search finding a trivial way to reproduce the baseline.
            low = max(1, int(np.ceil(self.min_threshold_frac * max_score)))
            if low > max_score:
                return -1_000_000.0
            threshold = trial.suggest_int("threshold", low, max_score)
            scores = comp_matrix @ weights

            if fold_splits is None:
                mask = scores >= threshold
                cnt = int(mask.sum())
                if cnt < self.min_n:
                    return -1_000_000.0 + cnt
                return float(pl[mask].mean())
            else:
                fold_expectancies = []
                for _, val_idx in fold_splits:
                    val_mask = scores[val_idx] >= threshold
                    cnt = int(val_mask.sum())
                    if cnt < max(5, self.min_n // self.cv_folds):
                        return -1_000_000.0 + cnt
                    fold_expectancies.append(float(pl[val_idx][val_mask].mean()))
                return float(np.mean(fold_expectancies))

        return objective

    def optimize_direction(self, df: pd.DataFrame, label: str, components: list[Component],
                            seed_offset: int = 0) -> WeightResult:
        """Search weights and threshold on the training window and evaluate them on the test window."""
        labels = [c[0] for c in components]
        train_df, test_df = self.chronological_split(df)

        baseline_train_exp_all = float(train_df[Column.PROFIT_LOSS.value].mean()) if len(train_df) else float("nan")
        baseline_test_exp_all = float(test_df[Column.PROFIT_LOSS.value].mean()) if len(test_df) else float("nan")

        if len(train_df) < self.min_n:
            return WeightResult(
                direction_label=label, total_train_n=len(train_df), total_test_n=len(test_df),
                weights={}, threshold=0, max_possible_score=0,
                train_n=len(train_df), train_expectancy=baseline_train_exp_all,
                train_hit_rate=float(train_df[PROFIT_HIT_COL].mean()) if len(train_df) else float("nan"),
                test_n=len(test_df), test_expectancy=baseline_test_exp_all,
                test_hit_rate=float(test_df[PROFIT_HIT_COL].mean()) if len(test_df) else float("nan"),
                test_total_pl=float(test_df[Column.PROFIT_LOSS.value].sum()) if len(test_df) else 0.0,
                baseline_train_expectancy=baseline_train_exp_all, baseline_test_expectancy=baseline_test_exp_all,
                equal_weight_best_threshold=0, n_trials_run=0,
                warning=f"Training set ({len(train_df)}) is smaller than --min-n ({self.min_n}); skipped.",
            )

        train_matrix = self.build_component_matrix(train_df, components)
        test_matrix = self.build_component_matrix(test_df, components) if len(test_df) else np.zeros((0, len(components)))
        train_pl = train_df[Column.PROFIT_LOSS.value].to_numpy(dtype=float)
        test_pl = test_df[Column.PROFIT_LOSS.value].to_numpy(dtype=float) if len(test_df) else np.array([])

        # Fair baseline: current equal-weight formula, but with its OWN best
        # threshold (found only on training data), evaluated the same way as
        # the optimized weights.
        baseline_exp, baseline_thresh, _ = self.best_equal_weight_threshold(train_matrix, train_pl)
        if len(test_df) and baseline_thresh > 0:
            baseline_scores_test = test_matrix.sum(axis=1)
            baseline_mask_test = baseline_scores_test >= baseline_thresh
            baseline_test_exp = float(test_pl[baseline_mask_test].mean()) if baseline_mask_test.sum() else float("nan")
        else:
            baseline_test_exp = baseline_test_exp_all

        objective = self.make_objective(train_matrix, train_pl, len(labels))
        sampler = optuna.samplers.TPESampler(seed=self.seed + seed_offset)
        study = optuna.create_study(direction="maximize", sampler=sampler)
        study.optimize(objective, n_trials=self.n_trials, show_progress_bar=False)

        best_params = study.best_trial.params
        weights = np.array([best_params[f"w_{i}"] for i in range(len(labels))])
        threshold = int(best_params["threshold"])
        weight_dict = dict(zip(labels, [int(w) for w in weights]))

        train_scores = train_matrix @ weights
        train_mask = train_scores >= threshold
        train_n = int(train_mask.sum())
        train_exp = float(train_pl[train_mask].mean()) if train_n else float("nan")
        train_hit = float(train_df[PROFIT_HIT_COL].to_numpy()[train_mask].mean()) if train_n else float("nan")

        warning = None
        if len(test_df) == 0:
            test_n, test_exp, test_hit, test_pl_sum = 0, float("nan"), float("nan"), 0.0
            warning = "No held-out test data available."
        else:
            test_scores = test_matrix @ weights
            test_mask = test_scores >= threshold
            test_n = int(test_mask.sum())
            if test_n == 0:
                test_exp, test_hit, test_pl_sum = float("nan"), float("nan"), 0.0
                warning = "Weighted filter matched ZERO trades in the held-out test window -- cannot confirm."
            else:
                test_exp = float(test_pl[test_mask].mean())
                test_hit = float(test_df[PROFIT_HIT_COL].to_numpy()[test_mask].mean())
                test_pl_sum = float(test_pl[test_mask].sum())
                if test_n < self.min_n:
                    warning = f"Held-out test subset only has {test_n} trades (< --min-n {self.min_n}) -- low confidence."

        return WeightResult(
            direction_label=label, total_train_n=len(train_df), total_test_n=len(test_df),
            weights=weight_dict, threshold=threshold, max_possible_score=int(weights.sum()),
            train_n=train_n, train_expectancy=train_exp, train_hit_rate=train_hit,
            test_n=test_n, test_expectancy=test_exp, test_hit_rate=test_hit, test_total_pl=test_pl_sum,
            baseline_train_expectancy=baseline_exp, baseline_test_expectancy=baseline_test_exp,
            equal_weight_best_threshold=baseline_thresh, n_trials_run=self.n_trials, warning=warning,
        )

    # ------------------------------------------------------------------
    # Entry-path stratification -- delegates to the shared EntryPathAnalyzer
    # (optimizer_constants.py), used identically by the other three scripts.
    # ------------------------------------------------------------------
    @staticmethod
    def resolve_entry_path_config(df: pd.DataFrame, pattern_score_col: str | None,
                                   cvd_score_col: str | None, min_pattern_score: float | None,
                                   min_cvd_score: float | None) -> dict[str, Any] | None:
        """See EntryPathAnalyzer.resolve_entry_path_config."""
        return EntryPathAnalyzer.resolve_entry_path_config(df, pattern_score_col, cvd_score_col,
                                                            min_pattern_score, min_cvd_score)

    @staticmethod
    def compute_entry_path(df: pd.DataFrame, pattern_col: str, cvd_col: str,
                            min_pattern: float, min_cvd: float) -> pd.Series:
        """See EntryPathAnalyzer.compute_entry_path."""
        return EntryPathAnalyzer.compute_entry_path(df, pattern_col, cvd_col, min_pattern, min_cvd)

    @staticmethod
    def strip_column(components: list[Component], col: str) -> list[Component]:
        """Drops any component that reads from `col` -- used to exclude a
        bucket's own classification column (tautological within that
        bucket), including when `col` appears inside an 'or' component."""
        return EntryPathAnalyzer.strip_column(components, col, ParameterOptimizer.component_columns)

    # ------------------------------------------------------------------
    # Result formatting
    # ------------------------------------------------------------------
    @staticmethod
    def print_result(r: WeightResult, min_n: int) -> None:
        """Prints one direction's weights, threshold and train/test figures next to the equal-weight baseline."""
        print(f"\n{'='*72}")
        print(f" {r.direction_label.upper()}")
        print(f"{'='*72}")
        print(f"Training window: {r.total_train_n} trades   Test window (held-out): {r.total_test_n} trades")

        if r.n_trials_run == 0:
            print(f"\n  SKIPPED: {r.warning}")
            return

        print(f"\nCurrent formula (all weights=1), best threshold found on training data: "
              f"score >= {r.equal_weight_best_threshold}")
        print(f"  TRAIN expectancy: ${r.baseline_train_expectancy:.2f}/trade")
        print(f"  TEST expectancy (same filter, held-out):  ${r.baseline_test_expectancy:.2f}/trade")

        print(f"\nOptuna-optimized weights ({r.n_trials_run} trials searched):")
        for label, w in r.weights.items():
            bar = "#" * w if w > 0 else "-"
            print(f"    {label:<38} weight = {w:<3} {bar}")
        print(f"  Score threshold: EntryScore >= {r.threshold}  (max possible score = {r.max_possible_score})")

        print(f"\n  TRAIN performance (subset matching the optimized weights, within the "
              f"{r.total_train_n}-trade training window):")
        print(f"    n={r.train_n}  hit_rate={r.train_hit_rate:.1%}  expectancy=${r.train_expectancy:.2f}/trade")

        print(f"\n  >>> TEST performance (held-out, the only trustworthy number) <<<")
        if r.test_n == 0:
            print(f"    n=0 -- filter never fired in the test window. Cannot confirm.")
        else:
            confidence = "OK" if r.test_n >= min_n else f"LOW CONFIDENCE (n={r.test_n} < min-n={min_n})"
            print(f"    n={r.test_n}  hit_rate={r.test_hit_rate:.1%}  expectancy=${r.test_expectancy:.2f}/trade  "
                  f"total_pl=${r.test_total_pl:.2f}  [{confidence}]")
            vs_baseline = r.test_expectancy - r.baseline_test_expectancy
            sign = "+" if vs_baseline >= 0 else ""
            print(f"    vs. equal-weight formula on same test window: {sign}${vs_baseline:.2f}/trade")
            if r.train_expectancy > 0 and (r.train_expectancy - r.test_expectancy) > 0.5 * abs(r.train_expectancy):
                print(f"    NOTE: expectancy dropped substantially from train to test "
                      f"(${r.train_expectancy:.2f} -> ${r.test_expectancy:.2f}) -- sign of overfitting. "
                      f"Treat these weights with skepticism.")

        if r.warning:
            print(f"\n  WARNING: {r.warning}")


# ============================================================================
# CLI
# ============================================================================
def main() -> None:
    """Optimize EntryScore weights on one merged trade CSV and print / write the report."""
    config = ConfigLoader.load_or_exit()
    settings = config.optimizer
    ew = settings.entryscore_weight
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv_path", type=existing_file, help="Path to the merged trade CSV")
    ap.add_argument("--min-n", type=int, default=settings.min_n,
                    help=f"Minimum trades required in any filtered training subset (default {settings.min_n})")
    ap.add_argument("--n-trials", type=int, default=ew.n_trials,
                    help=f"Number of Optuna trials per direction (default {ew.n_trials} -- this search space "
                         f"is larger than the threshold sweep, so it benefits from more trials)")
    ap.add_argument("--test-fraction", type=float, default=settings.test_fraction,
                    help=f"Fraction of trades (chronologically last) held out as the test set "
                         f"(default {settings.test_fraction})")
    ap.add_argument("--cv-folds", type=int, default=ew.cv_folds,
                    help=f"If > 1, cross-validate the objective across this many folds of training data "
                         f"(default {ew.cv_folds}; 1 = off)")
    ap.add_argument("--max-weight", type=int, default=ew.max_weight,
                    help=f"Maximum integer weight searched per component (default {ew.max_weight})")
    ap.add_argument("--min-threshold-frac", type=float, default=ew.min_threshold_frac,
                    help=f"Minimum score threshold searched, as a fraction of that trial's max "
                         f"possible score (default {ew.min_threshold_frac}). Prevents the search from 'winning' with "
                         "a near-zero threshold that just means 'any single component fired' -- "
                         "a degenerate filter indistinguishable from no filter, regardless of the "
                         "weights found. Set to 0 to disable and restore the unconstrained search.")
    ap.add_argument("--components", default=None,
                    help="Override the default component list, applied to BOTH directions. Format: "
                         "'Label1:col1:flag,Label2:col2:gt0,Label3:col3:lt0,Label4:colA|colB:or,...' "
                         "where comparison is 'flag' (column already 0/1), 'gt0' (column > 0), "
                         "'lt0' (column < 0), or 'or' (either of two flag columns is nonzero).")
    ap.add_argument("--components-long", default=None,
                    help="Override the component list for LONG only (same format as --components). "
                         "Falls back to --components or the default list if not given.")
    ap.add_argument("--components-short", default=None,
                    help="Override the component list for SHORT only (same format as --components-long).")
    ap.add_argument("--seed", type=int, default=settings.seed,
                    help=f"Random seed for reproducibility (default {settings.seed})")
    ap.add_argument("--output", default=None, help="Optional path to write the full JSON report")
    EntryPathAnalyzer.add_cli_args(ap)
    ConfigLoader.add_env_argument(ap)
    args = ap.parse_args()

    opt = ParameterOptimizer(min_n=args.min_n, n_trials=args.n_trials, test_fraction=args.test_fraction,
                              cv_folds=args.cv_folds, max_weight=args.max_weight,
                              min_threshold_frac=args.min_threshold_frac, seed=args.seed)

    df = opt.load_trades(args.csv_path)
    if args.components:
        base_components = opt.parse_components_arg(args.components)
    else:
        base_components = config.entry_score_components(config.strategy_for_file(args.csv_path))
    components_long = opt.parse_components_arg(args.components_long) if args.components_long else base_components
    components_short = opt.parse_components_arg(args.components_short) if args.components_short else base_components

    long_df, short_df = opt.split_by_direction(df)

    print(f"Loaded {len(df)} trades from {args.csv_path}")
    print(f"  Long: {len(long_df)}   Short: {len(short_df)}")
    print(f"  LONG EntryScore components ({len(components_long)}):")
    opt.print_components(components_long)
    print(f"  SHORT EntryScore components ({len(components_short)}):")
    opt.print_components(components_short)
    print(f"  max_weight={args.max_weight}, n_trials={args.n_trials}, "
          f"test_fraction={args.test_fraction}, cv_folds={args.cv_folds}")

    path_cfg = opt.resolve_entry_path_config(df, args.pattern_score_col, args.cvd_score_col,
                                              args.min_pattern_score, args.min_cvd_score)
    if path_cfg:
        print(f"  Entry-path stratification ON: pattern_col={path_cfg['pattern_col']} "
              f"(>= {path_cfg['min_pattern']}), cvd_col={path_cfg['cvd_col']} (>= {path_cfg['min_cvd']})")

    def run_one(sub_df: pd.DataFrame, label: str, seed_offset: int, use_components: list[Component]) -> WeightResult:
        """Optimize and print one subset of trades."""
        r = opt.optimize_direction(sub_df, label, use_components, seed_offset)
        opt.print_result(r, args.min_n)
        return r

    long_result = run_one(long_df, "long", 0, components_long)
    short_result = run_one(short_df, "short", 1, components_short)

    by_entry_path = {}
    if path_cfg:
        components_by_direction_and_path = {
            "long": {
                "pattern_only": opt.strip_column(components_long, path_cfg["pattern_col"]),
                "cvd_only": opt.strip_column(components_long, path_cfg["cvd_col"]),
                "both": components_long,
                "neither": components_long,
            },
            "short": {
                "pattern_only": opt.strip_column(components_short, path_cfg["pattern_col"]),
                "cvd_only": opt.strip_column(components_short, path_cfg["cvd_col"]),
                "both": components_short,
                "neither": components_short,
            },
        }

        print(f"\n{'#'*72}")
        print(" ENTRY-PATH BREAKDOWN")
        print(f"{'#'*72}")
        seed_offset = 2
        for direction_label, direction_df in [("long", long_df), ("short", short_df)]:
            path_series = opt.compute_entry_path(direction_df, path_cfg["pattern_col"], path_cfg["cvd_col"],
                                                  path_cfg["min_pattern"], path_cfg["min_cvd"])
            by_entry_path[direction_label] = {}
            for path_name in ["pattern_only", "cvd_only", "both", "neither"]:
                sub = direction_df[path_series == path_name].reset_index(drop=True)
                if path_name == "neither" and len(sub) == 0:
                    continue
                sub_label = f"{direction_label} ({path_name})"
                use_components = components_by_direction_and_path[direction_label][path_name]
                if len(sub) == 0 or not use_components:
                    print(f"\n{'='*72}\n {sub_label.upper()}\n{'='*72}")
                    print(f"  n={len(sub)}, components={len(use_components)} -- skipping "
                          f"(no trades and/or no components left to search).")
                    continue
                r = run_one(sub, sub_label, seed_offset, use_components)
                by_entry_path[direction_label][path_name] = r
                seed_offset += 1

    print(f"\n{'='*72}")
    print(" SUMMARY")
    print(f"{'='*72}")
    print("Only the TEST-window expectancy and the 'vs. equal-weight formula' line above")
    print("should inform any change to the live EntryScore weights. A positive number there")
    print("means the reweighted formula beat the current equal-weight formula on data neither")
    print("saw during the search. A filter with n=0 or LOW CONFIDENCE in the test window is")
    print("not yet confirmed -- gather more trades before changing the live weights.")
    if path_cfg:
        print("If the best weights differ between pattern_only and cvd_only for the same")
        print("direction, that's a real reason to weight those two entry paths' components")
        print("differently rather than share one formula across both.")

    if args.output:
        report = {
            "csv_path": args.csv_path, "min_n": args.min_n, "n_trials": args.n_trials,
            "test_fraction": args.test_fraction, "cv_folds": args.cv_folds, "max_weight": args.max_weight,
            "min_threshold_frac": args.min_threshold_frac,
            "long": asdict(long_result), "short": asdict(short_result),
        }
        if path_cfg:
            report["entry_path_config"] = path_cfg
            report["by_entry_path"] = {
                direction: {path_name: asdict(r) for path_name, r in paths.items()}
                for direction, paths in by_entry_path.items()
            }
        with open(args.output, "w") as f:
            json.dump(report, f, indent=2, default=float)
        print(f"\nFull JSON report written to {args.output}")


if __name__ == "__main__":
    main()