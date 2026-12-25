"""[reports] -- defaults of the analysis / report scripts."""

import re

from pydantic import Field, field_validator

from settings.base_setting import BaseSetting


class CostSetting(BaseSetting):
    """[reports.analyze_signals.costs] -- broker cost model (IB Fixed) used for sim_net."""

    commission_per_share: float = Field(ge=0)
    min_commission_per_order: float = Field(ge=0)
    sec_fee_rate: float = Field(ge=0)    # fraction of the sale value
    share_lot: int = Field(gt=0)         # position size is rounded down to a multiple of this


class AnalyzeSignalsSetting(BaseSetting):
    """[reports.analyze_signals] -- analyze_signals.py."""

    sim_target: float = Field(gt=0)   # ATR
    sim_stop: float = Field(gt=0)     # ATR
    equity: float = Field(gt=0)       # position size used for the cost estimate
    slippage: float = Field(ge=0)     # per share and side
    costs: CostSetting


class SignalCheckSetting(BaseSetting):
    """[reports.signal_check] -- ind_strat_signal_check.py."""

    entry_cutoff: str      # HH:MM, the strategy's SessionEntryMinutesLimit
    pending_bars: int = Field(ge=0)   # MaxBarsFromSignal + 1

    @field_validator("entry_cutoff")
    @classmethod
    def _hh_mm(cls, value: str) -> str:
        if not re.fullmatch(r"\d{2}:\d{2}", value):
            raise ValueError("must be HH:MM")
        return value


class SymbolReportSetting(BaseSetting):
    """[reports.symbol_report] -- symbol_signal_report.py."""

    excel_name: str   # file name inside paths.out_dir when --excel is not given


class ReportsSetting(BaseSetting):
    """One sub-table per report script."""

    analyze_signals: AnalyzeSignalsSetting
    signal_check: SignalCheckSetting
    symbol_report: SymbolReportSetting
