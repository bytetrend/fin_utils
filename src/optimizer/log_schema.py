"""
Fixed names of the ATS log and CSV schema: column names, file-name suffixes and the
fixed choices the configuration refers to.

These are names written by the MultiCharts strategies and indicators, so they are not
tunable and live in code as StrEnums (CLAUDE.md rule 3). Values that change between
runs (folders, strategy lists, thresholds, ...) live in config/config.toml instead.
"""

from enum import StrEnum

type LogRow = dict[str, str]
"""One CSV row of a strategy or indicator log, keyed by header name (values as read, unconverted)."""


class Column(StrEnum):
    """Every column name of the merged trade CSV (trade fields + ``ind_`` indicator fields)."""

    SYMBOL = "Symbol"
    ENTRY_DATE = "EntryDate"
    ENTRY_TIME = "EntryTime"
    ENTRY_NAME = "EntryName"
    ENTRY_PRICE = "EntryPrice"
    EXIT_DATE = "ExitDate"
    EXIT_TIME = "ExitTime"
    EXIT_NAME = "ExitName"
    EXIT_PRICE = "ExitPrice"
    SHARES = "Shares"
    PROFIT_LOSS = "Profit/Loss"
    BAR_NUMBER = "BarNumber"
    SIGNAL_BAR = "SignalBar"
    R_T = "R/T"
    IND_BAR_DATE = "ind_BarDate"
    IND_BAR_TIME = "ind_BarTime"
    IND_BAR_NUMBER = "ind_BarNumber"
    IND_TICK = "ind_Tick"
    IND_INTERVAL = "ind_Interval"
    IND_SIGNAL_SENT = "ind_SignalSent"
    IND_CVD_SPEED_PCT = "ind_CVDSpeedPct"
    IND_CVD_DELTA_PCT = "ind_CVDDeltaPct"
    IND_CVD_ACEL_PCT = "ind_CVDAcelPct"
    IND_CVD_ACEL_PCT_1 = "ind_CVDAcelPct_1"
    IND_DELTA_ATRS = "ind_DeltaATRs"
    IND_AVG_ATR = "ind_AvgATR"
    IND_BAR_ATR = "ind_BarATR"
    IND_BAR_ATR_1 = "ind_BarATR_1"
    IND_TREND_BAR_COUNT = "ind_TrendBarCount"
    IND_ANGLE = "ind_Angle"
    IND_PIP_SPEED = "ind_PipSpeed"
    IND_PIP_SPEED_NORM = "ind_PipSpeedNorm"
    IND_PIP_SPEED_ACEL = "ind_PipSpeedAcel"
    IND_PIP_SPEED_ACEL_NORM = "ind_PipSpeedAcelNorm"
    IND_ATRS_FROM_HMA = "ind_ATRsFromHma"
    IND_ATRS_FROM_SLOW_HMA = "ind_ATRsFromSlowHma"
    IND_DELTA_PIPS = "ind_DeltaPips"
    IND_PATTERN_ENTRY_SCORE = "ind_PatternEntryScore"
    IND_CVD_ENTRY_SCORE = "ind_CVDEntryScore"
    IND_PIP_SPEED_TREND_PCT = "ind_PipSpeedTrendPct"
    IND_HMA_GAP_STD_DEV = "ind_HMAGapStdDev"
    IND_HMA_GAP_MEAN = "ind_HMAGapMean"
    IND_HMA_GAP_CV = "ind_HMAGapCV"
    IND_HMA_SLOW_SIGNAL = "ind_HMASlowSignal"
    IND_TWOBARTRUERANGEVAL = "ind_TwoBarTrueRangeVal"
    IND_C1 = "ind_C1"
    IND_C2 = "ind_C2"
    IND_C3 = "ind_C3"
    IND_C4 = "ind_C4"
    IND_C5 = "ind_C5"
    IND_C6 = "ind_C6"
    IND_C7 = "ind_C7"
    IND_C8 = "ind_C8"
    IND_C9 = "ind_C9"
    IND_C10 = "ind_C10"
    IND_C11 = "ind_C11"
    IND_C12 = "ind_C12"
    IND_C13 = "ind_C13"
    IND_C14 = "ind_C14"
    IND_C15 = "ind_C15"
    IND_C16 = "ind_C16"
    IND_CLOSE = "ind_Close"
    IND_R_T = "ind_R/T"
    IND_COMPUTER_TIME = "ind_computertime"

    @classmethod
    def values(cls) -> list[str]:
        """All column names as plain strings, in declaration order."""
        return [c.value for c in cls]


class ColumnPrefix(StrEnum):
    """Prefixes the merge scripts put in front of the source log's field names."""

    IND = "ind_"         # indicator-log fields in <Strategy>-merged.csv
    ORDER = "order_"     # orders-log fields in <Strategy>-trade-order-merge.csv
    FLAG = "C"           # boolean condition flags of the indicator: C1, C2, ...
    IND_FLAG = "ind_C"   # the same flags once merged


class LogSuffix(StrEnum):
    """File-name endings of the strategy / indicator logs and of the pipeline outputs."""

    CSV = ".csv"
    # side files the indicator writes next to each log (not logs themselves)
    TRIGGER = "-trigger.csv"
    PARAMS = "-params.csv"
    IND_PARAMS = "-ind-params.csv"          # one shared indicator params file per strategy
    SIGNAL_PARAMS = "-signal-params.csv"    # one shared strategy params file per strategy
    # strategy logs
    TRADES = "-trades.csv"
    ORDERS = "-orders.csv"
    LEGS = "-legs.csv"
    SIGNALS = "-signals.csv"
    # pipeline outputs
    MERGED = "-merged.csv"
    MISSING_SIGNAL = "-missing-signal.csv"
    TRADE_ORDER_MERGE = "-trade-order-merge.csv"


class StrategyFamily(StrEnum):
    """How a strategy's flags and limits are laid out; drives strategy-specific analysis rules."""

    REVERSAL = "reversal"   # AtsFastReversal, AtsSlowReversal
    TREND = "trend"         # AtsTrendAcceleration


class ComponentMode(StrEnum):
    """How an EntryScore component is evaluated from its column(s)."""

    FLAG = "flag"   # column already 0/1, counts when nonzero
    GT0 = "gt0"     # column > 0
    LT0 = "lt0"     # column < 0
    OR = "or"       # either of two flag columns is nonzero


class Environment(StrEnum):
    """Configuration environments; each may have a config.<env>.toml overlay."""

    DEV = "dev"
    PROD = "prod"


class EnvVar(StrEnum):
    """Environment variables read by the settings loader (besides the ATS_<TABLE>_<KEY> overrides)."""

    ENV = "ATS_ENV"                 # dev | prod
    CONFIG_DIR = "ATS_CONFIG_DIR"   # folder holding config.toml (default: ./config next to the scripts)
