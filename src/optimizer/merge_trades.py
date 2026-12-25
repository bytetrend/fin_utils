"""
merge_trades.py -- merge each strategy's trades log with the indicator row of its signal bar.

For every <Strategy>-*-trades.csv under [paths] log_signal_dir, the indicator row of the
trade's signal bar (same symbol, date, interval and bar) is looked up in the indicator logs
under [paths] log_ind_dir and appended with an ``ind_`` prefix. Writes <Strategy>-merged.csv
and <Strategy>-missing-signal.csv (trades without an indicator row) to [paths] out_dir,
going through [paths] temp_out_dir first so a failed run leaves the old outputs in place.
"""
import argparse
import csv
import glob
import os
import shutil
from datetime import datetime

# Same folder: shared fix for logs whose non-signal rows are shifted one column.
from build_signals import detect_shift, unshift, is_signal_value, SIDE_SUFFIXES
from log_schema import ColumnPrefix, LogRow, LogSuffix
from settings import ConfigLoader

IND = ColumnPrefix.IND.value


def parse_args() -> argparse.Namespace:
    """Command line of the script (paths come from config.toml)."""
    parser = argparse.ArgumentParser(description="Merge trade and indicator CSV files.")
    parser.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="Search for matching CSV files recursively under [paths] log_signal_dir and log_ind_dir.",
    )
    parser.add_argument(
        "--extra-dir",
        "--extra_dir",
        dest="extra_dir",
        help="Read the logs from this subdirectory of the signal and indicator directories. "
             "Output always goes to [paths] out_dir.",
    )
    parser.add_argument(
        "--folders",
        help="Comma-separated subdirectories under the signal and indicator directories.",
    )
    ConfigLoader.add_env_argument(parser)
    return parser.parse_args()


def find_csv_files(base_dir: str, filename_pattern: str, recursive: bool = False) -> list[str]:
    """Sorted paths matching `filename_pattern` in `base_dir` (and below it when recursive); [] if missing."""
    if not os.path.isdir(base_dir):
        return []
    if recursive:
        pattern = os.path.join(base_dir, "**", filename_pattern)
        return sorted(glob.glob(pattern, recursive=True))
    pattern = os.path.join(base_dir, filename_pattern)
    return sorted(glob.glob(pattern))


def sanitize_fieldnames(fieldnames: list[str | None] | None) -> list[str]:
    """Header names stripped of whitespace, without None / empty entries."""
    cleaned = []
    for f in fieldnames or []:
        if f is None:
            continue
        name = str(f).strip()
        if name:
            cleaned.append(name)
    return cleaned


def norm_date_from_indicator(s: str | None) -> str:
    """Indicator BarDate (YYYYMMDD, YYYY-MM-DD or YYYY/MM/DD) as YYYYMMDD; unparsable text is returned stripped."""
    s = (s or '').strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y%m%d")
        except Exception:
            pass
    return s


def norm_time_from_indicator(s: str | None) -> str:
    """Indicator BarTime as HH:MM; unparsable text falls back to its first 5 characters."""
    s = (s or '').strip()
    for fmt in ("%H:%M:%S", "%H:%M", "%H%M"):
        try:
            return datetime.strptime(s, fmt).strftime("%H:%M")
        except Exception:
            pass
    # fallback: take first 5 chars
    return s[:5]


def norm_date_from_trade(s: str | None) -> str:
    """Trades-log EntryDate (MM/DD/YYYY, MM/DD/YY or YYYYMMDD) as YYYYMMDD; unparsable text is returned stripped."""
    s = (s or '').strip()
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y%m%d")
        except Exception:
            pass
    return s


def has_trade_and_signal_fields(row: object) -> bool:
    """True when a merged row holds at least one trade field and one signal field (rows without are dropped)."""
    if not isinstance(row, dict):
        return False

    trade_fields = [
        'Trade', 'EntryDate', 'EntryTime', 'EntryName', 'EntryPrice', 'ExitDate',
        'ExitTime', 'ExitName', 'ExitPrice', 'Shares', 'Profit/Loss', 'BarNumber',
        'SignalBar', 'R/T'
    ]
    signal_fields = ['Signal', 'SignalSent', 'ind_SignalSent', 'ind_Signal']

    has_trade = any((row.get(field) or '').strip() for field in trade_fields)
    has_signal = any((row.get(field) or '').strip() for field in signal_fields)
    return has_trade and has_signal


def norm_time_from_trade(s: str | None) -> str:
    """Trades-log time (HH:MM[:SS] or HHMM) as HH:MM; unparsable text falls back to its first 5 characters."""
    s = (s or '').strip()
    if ':' in s:
        for fmt in ("%H:%M:%S", "%H:%M"):
            try:
                return datetime.strptime(s, fmt).strftime("%H:%M")
            except Exception:
                pass
    else:
        s2 = s.zfill(4)
        try:
            return datetime.strptime(s2, "%H%M").strftime("%H:%M")
        except Exception:
            pass
    return s[:5]


def interval_from_name(fname: str) -> str:
    """Bar interval from a log name: <Strategy>-<Symbol>-<BarType>-<Interval>-... (ChartName)."""
    parts = os.path.basename(fname).split('-')
    try:
        return str(int(float(parts[3])))
    except (IndexError, ValueError):
        return ''


def to_int(x: str | None) -> int | None:
    """Integer value of a numeric CSV cell such as '1' or '-1.0'; None when it is not numeric."""
    try:
        return int(float((x or '').strip()))
    except ValueError:
        return None


def load_indicators(strategy: str, directories: list[str],
                    recursive: bool = False) -> tuple[dict[tuple[str, str, str, str], LogRow], list[str]]:
    """One indicator row per signal, keyed (symbol, date, interval, bar).

    The row used is the LAST row of the signal bar that still shows the setup
    (BasicSetup == signal direction). The first tick of a bar often has CVD values of 0
    because they aren't published yet; later ticks have the real values.
    Only SignalSent == +1/-1 marks a signal. Old logs whose non-signal rows are written
    one column off are detected per file and read back into the right fields.
    Returns ({(symbol, date, interval, bar): row}, indicator header). O(total rows)."""
    files = []
    for directory in directories:
        files.extend(find_csv_files(directory, f"{strategy}-*.csv", recursive=recursive))
    files = [f for f in files if not f.lower().endswith(SIDE_SUFFIXES)]
    fieldnames: list[str] | None = None
    bars: dict[tuple[str, str, str, str], list[LogRow]] = {}  # (symbol, date, interval, bar) -> rows in file order
    stats = {"files": 0, "files_shifted": 0, "signals": 0, "values_from_later_row": 0}
    for f in files:
        fname = os.path.basename(f)
        parts = fname.split('-')
        symbol = parts[1] if len(parts) > 1 else ''
        file_interval = interval_from_name(fname)
        stats["files"] += 1

        with open(f, newline='', encoding='utf-8') as fh:
            reader = csv.DictReader(fh)
            if reader.fieldnames is not None:
                cleaned = sanitize_fieldnames(reader.fieldnames)
                if fieldnames is None:
                    fieldnames = cleaned
            rows = []
            for row in reader:
                row = {k: v for k, v in row.items() if k is not None and str(k).strip()}
                if (row.get('BarNumber') or '').strip() in ('', 'BarNumber'):
                    continue  # blank or repeated header row
                rows.append(row)
        shifted, _, _ = detect_shift(rows)
        if shifted:
            stats["files_shifted"] += 1
            for row in rows:
                if not is_signal_value(row.get('SignalSent')):
                    unshift(row)
        for row in rows:
            bdate = norm_date_from_indicator(row.get('BarDate', ''))
            bnum = (row.get('BarNumber') or '').strip()
            interval = str(to_int(row.get('Interval')) or '') or file_interval
            bars.setdefault((symbol, bdate, interval, bnum), []).append(row)

    indicators = {}
    for key, rows in bars.items():
        sig_rows = [r for r in rows if is_signal_value(r.get('SignalSent'))]
        if not sig_rows:
            continue
        sg = to_int(sig_rows[0].get('SignalSent'))
        setup_rows = [r for r in rows if to_int(r.get('BasicSetup')) == sg]
        best = setup_rows[-1] if setup_rows else sig_rows[-1]
        if best is not sig_rows[0]:
            stats["values_from_later_row"] += 1
        indicators[key] = best
        stats["signals"] += 1
    print(f"{strategy}: indicator files {stats['files']} (shifted layout fixed in {stats['files_shifted']}), "
          f"signals {stats['signals']}, values taken from a later tick for {stats['values_from_later_row']}")
    return indicators, (fieldnames or [])


def process_strategy(strategy: str, signal_dirs: list[str], indicator_dirs: list[str], temp_out_dir: str,
                     recursive: bool = False) -> None:
    """Writes <strategy>-merged.csv (and -missing-signal.csv when some trades have no indicator row) to temp_out_dir."""
    indicators, ind_fields = load_indicators(
        strategy, indicator_dirs, recursive=recursive
    )
    # Fallback when a trade file name has no interval: (symbol, date, bar), only if unambiguous.
    by_no_interval = {}
    for (symbol, bdate, _interval, bnum), row in indicators.items():
        by_no_interval.setdefault((symbol, bdate, bnum), []).append(row)
    missing_out_path = os.path.join(temp_out_dir, f"{strategy}{LogSuffix.MISSING_SIGNAL}")
    if os.path.exists(missing_out_path):
        os.remove(missing_out_path)
    trade_files = []
    for directory in signal_dirs:
        trade_files.extend(
            find_csv_files(directory, f"{strategy}-*{LogSuffix.TRADES}", recursive=recursive)
        )
    merged_rows = []
    missing_rows = []
    trade_fields = None
    for tf in trade_files:
        # Extract symbol from filename: Strategy-Symbol-*-trades.csv
        fname = os.path.basename(tf)
        parts = fname.split('-')
        symbol = parts[1] if len(parts) > 1 else ''
        interval = interval_from_name(fname)

        with open(tf, newline='', encoding='utf-8') as fh:
            reader = csv.DictReader(fh)
            if reader.fieldnames is not None:
                cleaned = sanitize_fieldnames(reader.fieldnames)
                if trade_fields is None:
                    trade_fields = cleaned
            for tro in reader:
                tro = {k: v for k, v in tro.items() if k is not None and str(k).strip()}
                edate = norm_date_from_trade(tro.get('EntryDate', ''))
                sbar = (tro.get('SignalBar') or '').strip()
                # Interval is part of the key: 10- and 20-tick charts reuse the same bar numbers.
                ind = indicators.get((symbol, edate, interval, sbar))
                if not ind and not interval:
                    cands = by_no_interval.get((symbol, edate, sbar), [])
                    ind = cands[0] if len(cands) == 1 else None
                merged = dict(tro)
                if ind:
                    for k, v in ind.items():
                        if k is None or not str(k).strip():
                            continue
                        merged[f'{IND}{k}'] = v
                else:
                    # still add ind_ fields as empty to keep columns consistent
                    for k in sanitize_fieldnames(ind_fields):
                        merged[f'{IND}{k}'] = ''
                    trade_row = {field: tro.get(field, '') for field in sanitize_fieldnames(trade_fields)}
                    missing_rows.append({"filename": fname, **trade_row})
                merged_rows.append(merged)
    if trade_fields is None:
        print(f"No trade files found for strategy {strategy}")
        return
    # build output fieldnames: trades fields then ind_ fields
    out_fields = sanitize_fieldnames(trade_fields)
    # ensure ind fields unique and in original order
    for f in sanitize_fieldnames(ind_fields):
        pref = f'{IND}{f}'
        if pref not in out_fields:
            out_fields.append(pref)
    out_path = os.path.join(temp_out_dir, f"{strategy}{LogSuffix.MERGED}")
    with open(out_path, 'w', newline='', encoding='utf-8') as outfh:
        writer = csv.DictWriter(outfh, fieldnames=out_fields, extrasaction='ignore')
        writer.writeheader()
        written = 0
        for r in merged_rows:
            if not has_trade_and_signal_fields(r):
                continue
            writer.writerow(r)
            written += 1
    print(f"Wrote {written} merged rows to {out_path}")

    if missing_rows:
        missing_fields = ['filename'] + sanitize_fieldnames(trade_fields)
        with open(missing_out_path, 'w', newline='', encoding='utf-8') as outfh:
            writer = csv.DictWriter(outfh, fieldnames=missing_fields, extrasaction='ignore')
            writer.writeheader()
            for row in missing_rows:
                writer.writerow(row)
        print(f"Wrote {len(missing_rows)} missing-indicator rows to {missing_out_path}")


def main() -> None:
    """Merge every configured strategy, then move the results from temp_out_dir to out_dir."""
    config = ConfigLoader.load_or_exit()
    args = parse_args()
    log_signal_dir = str(config.paths.log_signal_dir)
    log_ind_dir = str(config.paths.log_ind_dir)
    out_dir = str(config.paths.out_dir)
    temp_out_dir = str(config.paths.temp_out_dir)
    if args.extra_dir:
        log_signal_dir = os.path.join(log_signal_dir, args.extra_dir)
        log_ind_dir = os.path.join(log_ind_dir, args.extra_dir)
    folders = [folder.strip() for folder in args.folders.split(",")] if args.folders else []
    if any(not folder for folder in folders):
        raise SystemExit("--folders must contain a comma-separated list of non-empty folder names.")
    signal_dirs = [os.path.join(log_signal_dir, folder) for folder in folders] or [log_signal_dir]
    indicator_dirs = [os.path.join(log_ind_dir, folder) for folder in folders] or [log_ind_dir]
    os.makedirs(temp_out_dir, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)
    for s in config.strategy_names:
        process_strategy(
            s,
            signal_dirs=signal_dirs,
            indicator_dirs=indicator_dirs,
            temp_out_dir=temp_out_dir,
            recursive=args.recursive,
        )
    # Move temp files to final location
    for s in config.strategy_names:
        for suffix in [LogSuffix.MERGED, LogSuffix.MISSING_SIGNAL]:
            src = os.path.join(temp_out_dir, f"{s}{suffix}")
            dst = os.path.join(out_dir, f"{s}{suffix}")
            if os.path.exists(src):
                shutil.move(src, dst)
                print(f"Moved {src} to {dst}")
            elif suffix == LogSuffix.MISSING_SIGNAL and os.path.exists(dst):
                os.remove(dst)
                print(f"Removed stale {dst}")
    print('Done')


if __name__ == '__main__':
    main()