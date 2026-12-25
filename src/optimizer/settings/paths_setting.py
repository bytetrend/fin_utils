"""[paths] -- the log folders the pipeline reads and the folders it writes to."""

from pathlib import Path

from settings.base_setting import BaseSetting


class PathsSetting(BaseSetting):
    """Input and output folders shared by every script of the pipeline."""

    log_signal_dir: Path   # strategy logs: trades, orders, legs, signals, params
    log_ind_dir: Path      # indicator logs (+ their -trigger / -params side files)
    out_dir: Path          # merged CSVs, reports and optimizer outputs
    temp_out_dir: Path     # merge_trades.py writes here first, then moves to out_dir
