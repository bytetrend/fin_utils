"""
optimizer_constants.py

Shared non-tunable constants and utility classes used across the ATS
parameter-optimization toolchain:

    ats_param_optimizer.py           -- GridSearchOptimizer
    ats_optuna_optimizer.py          -- BayesianThresholdOptimizer
    ats_feature_importance.py        -- FeatureImportanceAnalyzer
    ats_entryscore_weight_optimizer.py -- ParameterOptimizer
    ats_performance_report.py        -- PerformanceReportGenerator

Column names live in log_schema.Column. Strategy names, per-strategy parameter
columns, EntryScore components and tuning defaults live in config/config.toml
(loaded through the settings package).
"""

from argparse import ArgumentParser, ArgumentTypeError
from collections.abc import Callable, Collection, Iterable
from os.path import isfile
from typing import Any

import numpy as np
import pandas as pd
import re

from log_schema import Column, ColumnPrefix


def existing_file(path: str) -> str:
    """Validate a required input-file argument before starting a CLI process."""
    if not isfile(path):
        raise ArgumentTypeError(f"input file does not exist: {path}")
    return path


# Derived, script-internal column (not present in the source CSV) -- added by
# TradeDataLoader.load_trades to every loaded DataFrame.
PROFIT_HIT_COL = "ProfitHit"

# Prefix used by the strategy's boolean condition flags (C1, C2, ... C16).
BOOLEAN_FLAG_PREFIX = ColumnPrefix.IND_FLAG.value

# Columns that are identifiers / timestamps / raw metadata, not tunable
# continuous entry-filter parameters. Used by scripts that auto-detect
# candidate parameters from the CSV.
NON_PARAM_COLUMNS = frozenset({
    Column.SYMBOL.value, Column.ENTRY_DATE.value, Column.ENTRY_TIME.value,
    Column.ENTRY_NAME.value, Column.ENTRY_PRICE.value, Column.EXIT_DATE.value,
    Column.EXIT_TIME.value, Column.EXIT_NAME.value, Column.EXIT_PRICE.value,
    Column.SHARES.value, Column.PROFIT_LOSS.value, Column.BAR_NUMBER.value,
    Column.SIGNAL_BAR.value, Column.R_T.value, Column.IND_BAR_DATE.value,
    Column.IND_BAR_TIME.value, Column.IND_BAR_NUMBER.value, Column.IND_TICK.value,
    Column.IND_INTERVAL.value, Column.IND_SIGNAL_SENT.value, Column.IND_CLOSE.value,
    Column.IND_R_T.value, Column.IND_COMPUTER_TIME.value, PROFIT_HIT_COL,
})

# Entry-path stratification candidates (see EntryPathAnalyzer below).
PATTERN_SCORE_COL_CANDIDATES = [Column.IND_PATTERN_ENTRY_SCORE.value]
CVD_SCORE_COL_CANDIDATES = [Column.IND_CVD_ENTRY_SCORE.value]


# ============================================================================
# TradeDataLoader -- shared CSV loading + direction splitting.
# ============================================================================
class TradeDataLoader:
    """Loads a merged trade CSV into a DataFrame and splits it by trade direction."""

    @staticmethod
    def _drop_invalid_date_rows(df: pd.DataFrame, column: str) -> pd.DataFrame:
        """Coerce a date-like column and drop rows whose date value could not be parsed.

        This keeps optimization runs going when a dirty merged CSV contains a few
        malformed dates like '/0/1900' instead of failing the entire job.
        """
        import warnings

        if column not in df.columns:
            return df

        parsed = pd.to_datetime(df[column].astype(str).str.strip(), errors="coerce")
        invalid = parsed.isna()
        if invalid.any():
            warnings.warn(
                f"Dropping {int(invalid.sum())} row(s) with invalid '{column}' values while loading trade data."
            )
            df = df.loc[~invalid].copy()
            df[column] = parsed.loc[~invalid]
        else:
            df = df.copy()
            df[column] = parsed
        return df

    @staticmethod
    def load_trades(csv_path: str, sort_by_entry_date: bool = False) -> pd.DataFrame:
        """Loads a merged trade CSV, strips column whitespace, validates the
        two required columns, and adds the derived ProfitHit column.

        If `sort_by_entry_date` is True (needed by anything doing a
        chronological train/test split), EntryDate is parsed and the
        DataFrame sorted by it, with a warning if EntryDate isn't present
        (falls back to row order as the chronological proxy).
        """
        import warnings

        df = pd.read_csv(csv_path)
        df.columns = [c.strip() for c in df.columns]
        if Column.PROFIT_LOSS.value not in df.columns:
            raise ValueError(f"Expected a '{Column.PROFIT_LOSS.value}' column in the CSV.")
        if Column.IND_SIGNAL_SENT.value not in df.columns:
            raise ValueError(f"Expected an '{Column.IND_SIGNAL_SENT.value}' column (1=long, -1=short).")
        df[PROFIT_HIT_COL] = df[Column.PROFIT_LOSS.value] > 0

        for col in (Column.ENTRY_DATE.value, Column.EXIT_DATE.value):
            if col in df.columns:
                df = TradeDataLoader._drop_invalid_date_rows(df, col)

        if sort_by_entry_date:
            if Column.ENTRY_DATE.value in df.columns:
                df = df.sort_values(Column.ENTRY_DATE.value).reset_index(drop=True)
            else:
                warnings.warn(
                    "No EntryDate column found -- using row order as the chronological "
                    "proxy for the train/test split. If your CSV isn't already in "
                    "chronological order, the train/test split is not meaningful."
                )
        return df

    @staticmethod
    def split_by_direction(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Returns (long_df, short_df), each reset-indexed."""
        long_df = df[df[Column.IND_SIGNAL_SENT.value] == 1].reset_index(drop=True)
        short_df = df[df[Column.IND_SIGNAL_SENT.value] == -1].reset_index(drop=True)
        return long_df, short_df


# ============================================================================
# ColumnSelector -- shared "which columns are tunable continuous parameters"
# logic. Parametrized because scripts differ slightly in what they want:
# ats_param_optimizer.py / ats_optuna_optimizer.py exclude boolean C-flags
# (handled separately) and require >=3 unique values; ats_feature_importance.py
# wants the C-flags included (it ranks them alongside everything else) and
# only requires >=2 unique values.
# ============================================================================
class ColumnSelector:
    """Decides which CSV columns are tunable continuous parameters and which are boolean condition flags."""

    @staticmethod
    def get_param_columns(df: pd.DataFrame, explicit: list[str] | None = None,
                           non_param_columns: Collection[str] | None = None,
                           exclude_boolean_flags: bool = True,
                           min_unique: int = 3) -> list[str]:
        """Parameter columns: `explicit` ones (validated, comparison suffixes such as '<98' stripped), else every
        numeric column outside `non_param_columns` with at least `min_unique` distinct values.

        Raises ValueError naming every explicit column that is not in the CSV.
        """
        if non_param_columns is None:
            non_param_columns = NON_PARAM_COLUMNS
        if explicit:
            # Allow explicit parameters to include comparison operators (e.g.
            # "ind_DeltaPips<98.0"). Extract the column name on the LHS of any
            # comparison so callers can pass constraints without breaking the
            # column-selection logic. Return the plain column names in the same
            # order as provided.
            processed = []
            missing = []
            for token in explicit:
                m = re.match(r'^\s*([^<>=!]+?)\s*(?:[<>]=?|==|!=)\s*(.+)$', token)
                col = m.group(1).strip() if m else token.strip()
                if col not in df.columns:
                    missing.append(token)
                else:
                    processed.append(col)
            if missing:
                raise ValueError(f"Requested parameters not found in CSV: {missing}")
            return processed

        params = []
        for c in df.columns:
            if c in non_param_columns:
                continue
            if exclude_boolean_flags and c.startswith(BOOLEAN_FLAG_PREFIX) and c[len(BOOLEAN_FLAG_PREFIX):].isdigit():
                continue
            if not pd.api.types.is_numeric_dtype(df[c]):
                continue
            if df[c].nunique(dropna=True) < min_unique:
                continue
            params.append(c)
        return params

    @staticmethod
    def get_boolean_flag_columns(df: pd.DataFrame) -> list[str]:
        """The ind_C<number> condition-flag columns, in CSV order."""
        return [c for c in df.columns
                if c.startswith(BOOLEAN_FLAG_PREFIX) and c[len(BOOLEAN_FLAG_PREFIX):].isdigit()]


# ============================================================================
# EntryPathAnalyzer -- shared entry-path stratification.
#
# If a strategy enters via (PatternEntryScore >= Min Or CVDEntryScore >= Min),
# pooling all trades together for analysis mixes two potentially distinct
# trade populations. These helpers classify each trade as pattern_only /
# cvd_only / both / neither, based on which side of that OR-gate actually
# fired, so each can be analyzed independently.
# ============================================================================
class EntryPathAnalyzer:
    """Splits trades by which side of the PatternEntryScore-or-CVDEntryScore gate fired (see the comment above)."""

    @staticmethod
    def autodetect_column(df: pd.DataFrame, candidates: Iterable[str], override: str | None = None) -> str | None:
        """`override` if it is a column (else None); without one, the first candidate present in the CSV."""
        if override:
            return override if override in df.columns else None
        for c in candidates:
            if c in df.columns:
                return c
        return None

    @staticmethod
    def compute_entry_path(df: pd.DataFrame, pattern_col: str, cvd_col: str,
                            min_pattern: float, min_cvd: float) -> pd.Series:
        """Returns a Series of 'pattern_only' / 'cvd_only' / 'both' / 'neither'
        per trade. 'neither' should be rare/absent in a clean log (a trade
        shouldn't have been taken if neither cleared its minimum) but is kept
        as a visible bucket rather than silently dropped, in case of logging
        quirks or a formula that's evolved since the trade was taken."""
        pattern_fired = df[pattern_col] >= min_pattern
        cvd_fired = df[cvd_col] >= min_cvd
        path = np.select(
            [pattern_fired & cvd_fired, pattern_fired & ~cvd_fired, (~pattern_fired) & cvd_fired],
            ["both", "pattern_only", "cvd_only"],
            default="neither",
        )
        return pd.Series(path, index=df.index)

    @staticmethod
    def resolve_entry_path_config(df: pd.DataFrame, pattern_score_col: str | None,
                                   cvd_score_col: str | None, min_pattern_score: float | None,
                                   min_cvd_score: float | None) -> dict[str, Any] | None:
        """Returns a dict with resolved column names if entry-path splitting is
        requested and possible, else None (caller should behave exactly as if
        entry-path stratification were never requested)."""
        if min_pattern_score is None or min_cvd_score is None:
            return None
        pattern_col = EntryPathAnalyzer.autodetect_column(df, PATTERN_SCORE_COL_CANDIDATES, pattern_score_col)
        cvd_col = EntryPathAnalyzer.autodetect_column(df, CVD_SCORE_COL_CANDIDATES, cvd_score_col)
        if pattern_col is None or cvd_col is None:
            missing = []
            if pattern_col is None:
                missing.append(f"pattern score column (tried {pattern_score_col or PATTERN_SCORE_COL_CANDIDATES})")
            if cvd_col is None:
                missing.append(f"cvd score column (tried {cvd_score_col or CVD_SCORE_COL_CANDIDATES})")
            print(f"WARNING: --min-pattern-score/--min-cvd-score given but couldn't find: {'; '.join(missing)}. "
                  f"Skipping entry-path stratification. Use --pattern-score-col/--cvd-score-col to specify exact "
                  f"column names if your CSV uses different ones.")
            return None
        return {"pattern_col": pattern_col, "cvd_col": cvd_col,
                "min_pattern": min_pattern_score, "min_cvd": min_cvd_score}

    @staticmethod
    def add_cli_args(ap: ArgumentParser) -> None:
        """Registers the --min-pattern-score / --min-cvd-score / --pattern-score-col
        / --cvd-score-col arguments shared by every script that supports
        entry-path stratification."""
        ap.add_argument("--min-pattern-score", type=float, default=None,
                        help="Enables entry-path stratification (requires --min-cvd-score too). "
                             "The MinPatternEntryScore threshold used live, so trades can be classified "
                             "as pattern_only / cvd_only / both based on which side of the OR-gate fired.")
        ap.add_argument("--min-cvd-score", type=float, default=None,
                        help="Companion to --min-pattern-score; the MinCVDEntryScore threshold used live.")
        ap.add_argument("--pattern-score-col", default=None,
                        help=f"Column holding the PatternEntryScore value. Auto-detected from "
                             f"{PATTERN_SCORE_COL_CANDIDATES} if not given.")
        ap.add_argument("--cvd-score-col", default=None,
                        help=f"Column holding the CVDEntryScore value. Auto-detected from "
                             f"{CVD_SCORE_COL_CANDIDATES} if not given.")

    @staticmethod
    def strip_column[T](components: list[T], col: str,
                        component_columns_fn: Callable[[T], Collection[str]]) -> list[T]:
        """Drops any component that reads from `col` -- used to exclude a
        bucket's own classification column (tautological within that
        bucket). `component_columns_fn` extracts the column(s) a component
        reads from (a script-specific detail, e.g. ats_entryscore_weight_
        optimizer.py's components can read from 2 columns via an 'or' type)."""
        return [c for c in components if col not in component_columns_fn(c)]
