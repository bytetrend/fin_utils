#!/usr/bin/env python3
"""
symbol_signal_report.py

Counts how many signals each symbol generated, per strategy, from the
indicator logs under [paths] log_ind_dir of config/config.toml, e.g.
    AtsFastReversal-WDC-0-10-9-0.60-19-30-20-30-20.0-100-20261218-161236.csv

Its purpose is to find symbols that produce few or no signals so they can be
dropped from the back test.

A signal is one bar whose SignalSent is +1/-1 -- the same rule merge_trades.py
uses. A signal bar usually spans several tick rows, so signals are counted once
per (symbol, date, interval, bar). The same bar found in two files (or in two
--folders) is also counted once. Counts are totals across all intervals and dates.

Symbols with indicator files but no signals are listed with a count of 0 and
highlighted, since they are the main candidates for removal.

Usage:
    python symbol_signal_report.py [--folders A,B] [-r] [--extra-dir X]
                                   [--strategies S1,S2] [--excel FILE]

Excel output:
    - All Strategies: one row per symbol, total signals plus one column per strategy
    - <Strategy>:     one sheet per strategy with Signals, Long, Short, Files,
                      Intervals, First/Last date
"""

import argparse
import csv
import glob
import os
from datetime import datetime
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.worksheet import Worksheet

# Same folder: shared helper so "what is a signal" matches merge_trades.py.
from build_signals import is_signal_value, SIDE_SUFFIXES
from log_schema import LogSuffix
from settings import ConfigLoader

type SymbolStats = dict[str, Any]
"""{signals, long, short, files: int, intervals: set[str], first, last: YYYYMMDD str} for one symbol."""

HEADER_FONT = Font(bold=True, color="FFFFFF")
HEADER_FILL = PatternFill(start_color="366092", end_color="366092", fill_type="solid")
ZERO_FILL = PatternFill(start_color="F8CBAD", end_color="F8CBAD", fill_type="solid")
TOTAL_FONT = Font(bold=True)


# ----------------------------------------------------------------------------
# Arguments
# ----------------------------------------------------------------------------
def parse_args(excel_name: str) -> argparse.Namespace:
    """Command line of the script; `excel_name` is only shown in the --excel help."""
    parser = argparse.ArgumentParser(
        description="Count signals per symbol for each strategy from the indicator logs."
    )
    parser.add_argument(
        "-r", "--recursive", action="store_true",
        help="Search for indicator CSV files recursively under [paths] log_ind_dir.",
    )
    parser.add_argument(
        "--extra-dir", "--extra_dir", dest="extra_dir",
        help="Append this subdirectory to the indicator and output directories.",
    )
    parser.add_argument(
        "--folders",
        help="Comma-separated subdirectories under the indicator directory.",
    )
    parser.add_argument(
        "--strategies",
        help="Comma-separated strategy names (default: every [strategies] entry of config.toml).",
    )
    parser.add_argument(
        "--excel", default=None,
        help=f"Excel output path (default: <[paths] out_dir>\\{excel_name}).",
    )
    ConfigLoader.add_env_argument(parser)
    return parser.parse_args()


def split_list(value: str | None, flag: str) -> list[str]:
    """'A, B' -> ['A', 'B']; None -> []. Exits when an item is empty, naming `flag`."""
    items = [v.strip() for v in value.split(",")] if value else []
    if any(not v for v in items):
        raise SystemExit(f"{flag} must contain a comma-separated list of non-empty names.")
    return items


# ----------------------------------------------------------------------------
# Helpers (same parsing as merge_trades.py)
# ----------------------------------------------------------------------------
def find_csv_files(base_dir: str, filename_pattern: str, recursive: bool = False) -> list[str]:
    """Sorted paths matching `filename_pattern` in `base_dir` (and below it when recursive); [] if missing."""
    if not os.path.isdir(base_dir):
        return []
    if recursive:
        return sorted(glob.glob(os.path.join(base_dir, "**", filename_pattern), recursive=True))
    return sorted(glob.glob(os.path.join(base_dir, filename_pattern)))


def norm_date(s: str | None) -> str:
    """Any of the log date formats as YYYYMMDD; unparsable text is returned stripped."""
    s = (s or "").strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y%m%d")
        except ValueError:
            pass
    return s


def interval_from_name(fname: str) -> str:
    """Bar interval from a log name: <Strategy>-<Symbol>-<BarType>-<Interval>-..."""
    parts = os.path.basename(fname).split("-")
    try:
        return str(int(float(parts[3])))
    except (IndexError, ValueError):
        return ""


def to_int(x: str | None) -> int | None:
    """Integer value of a numeric CSV cell such as '1' or '-1.0'; None when it is not numeric."""
    try:
        return int(float((x or "").strip()))
    except ValueError:
        return None


def fmt_date(yyyymmdd: str | None) -> str:
    """YYYYMMDD -> YYYY-MM-DD for the report; other text is returned unchanged ('' for None)."""
    try:
        return datetime.strptime(yyyymmdd, "%Y%m%d").strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return yyyymmdd or ""


# ----------------------------------------------------------------------------
# Counting
# ----------------------------------------------------------------------------
def count_signals(strategy: str, directories: list[str], recursive: bool = False) -> dict[str, SymbolStats]:
    """Returns {symbol: stats} for one strategy.

    stats = {signals, long, short, files, intervals:set, first, last}.
    Every symbol with at least one indicator file is included, even with 0 signals.
    """
    files = []
    for directory in directories:
        files.extend(find_csv_files(directory, f"{strategy}-*.csv", recursive=recursive))
    # Trade logs never live under ind, but skip them in case one was copied there.
    files = [f for f in files if not f.lower().endswith(LogSuffix.TRADES)]
    files = [f for f in files if not f.lower().endswith(SIDE_SUFFIXES)]

    symbols: dict[str, SymbolStats] = {}
    seen: dict[tuple[str, str, str, str], int] = {}  # (symbol, date, interval, bar) -> direction of the first signal row
    for f in files:
        fname = os.path.basename(f)
        parts = fname.split("-")
        symbol = parts[1] if len(parts) > 1 else ""
        file_interval = interval_from_name(fname)
        st = symbols.setdefault(symbol, {
            "signals": 0, "long": 0, "short": 0, "files": 0,
            "intervals": set(), "first": "", "last": "",
        })
        st["files"] += 1

        with open(f, newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                row = {str(k).strip(): v for k, v in row.items() if k is not None and str(k).strip()}
                bnum = (row.get("BarNumber") or "").strip()
                if bnum in ("", "BarNumber"):
                    continue  # blank or repeated header row
                # Rows written one column off (old logs) are only the NON-signal rows,
                # so SignalSent on a real signal row is always in the right place.
                if not is_signal_value(row.get("SignalSent")):
                    continue
                bdate = norm_date(row.get("BarDate", ""))
                interval = str(to_int(row.get("Interval")) or "") or file_interval
                key = (symbol, bdate, interval, bnum)
                if key in seen:
                    continue
                direction = to_int(row.get("SignalSent")) or 0
                seen[key] = direction

                st["signals"] += 1
                if direction > 0:
                    st["long"] += 1
                elif direction < 0:
                    st["short"] += 1
                if interval:
                    st["intervals"].add(interval)
                if bdate:
                    st["first"] = min(st["first"], bdate) if st["first"] else bdate
                    st["last"] = max(st["last"], bdate) if st["last"] else bdate

    total = sum(s["signals"] for s in symbols.values())
    zero = sum(1 for s in symbols.values() if s["signals"] == 0)
    print(f"{strategy}: {len(files)} indicator files, {len(symbols)} symbols, "
          f"{total} signals, {zero} symbols with no signals")
    return symbols


def sort_key_interval(iv: str) -> tuple[int, float | str]:
    """Sort key that orders numeric intervals numerically, before any non-numeric ones."""
    try:
        return (0, float(iv))
    except ValueError:
        return (1, iv)


# ----------------------------------------------------------------------------
# Excel
# ----------------------------------------------------------------------------
def write_header(ws: Worksheet, headers: list[str], widths: list[int]) -> None:
    """Styled header row with column widths; freezes the panes below it."""
    for col, (header, width) in enumerate(zip(headers, widths), 1):
        cell = ws.cell(row=1, column=col, value=header)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        ws.column_dimensions[cell.column_letter].width = width
    ws.freeze_panes = "A2"


def write_rows(ws: Worksheet, rows: list[list[Any]], zero_col_index: int) -> int:
    """Writes rows from row 2; rows whose value at zero_col_index is 0 are highlighted.

    Returns the row number after a one-row gap, where the total row goes."""
    for r, values in enumerate(rows, 2):
        highlight = values[zero_col_index] == 0
        for c, value in enumerate(values, 1):
            cell = ws.cell(row=r, column=c, value=value)
            if highlight:
                cell.fill = ZERO_FILL
    return len(rows) + 2


def write_total_row(ws: Worksheet, row: int, label: str, values: list[int | None]) -> None:
    """Bold total row: `label` in column A, then `values` from column B (None leaves the cell empty)."""
    ws.cell(row=row, column=1, value=label).font = TOTAL_FONT
    for c, value in enumerate(values, 2):
        if value is not None:
            ws.cell(row=row, column=c, value=value).font = TOTAL_FONT


def write_strategy_sheet(wb: Workbook, strategy: str, symbols: dict[str, SymbolStats]) -> None:
    """One sheet per strategy: a row per symbol, most signals first, with a total row."""
    ws = wb.create_sheet(strategy[:31])  # Excel sheet name limit
    headers = ["Symbol", "Signals", "Long", "Short", "Files", "Intervals", "First Date", "Last Date"]
    write_header(ws, headers, [12, 10, 8, 8, 8, 22, 12, 12])
    if not symbols:
        ws["A2"] = "No indicator files found"
        return
    ordered = sorted(symbols.items(), key=lambda kv: (-kv[1]["signals"], kv[0]))
    rows = [
        [
            sym, st["signals"], st["long"], st["short"], st["files"],
            ", ".join(sorted(st["intervals"], key=sort_key_interval)),
            fmt_date(st["first"]), fmt_date(st["last"]),
        ]
        for sym, st in ordered
    ]
    next_row = write_rows(ws, rows, zero_col_index=1)
    write_total_row(ws, next_row, "TOTAL", [
        sum(s["signals"] for s in symbols.values()),
        sum(s["long"] for s in symbols.values()),
        sum(s["short"] for s in symbols.values()),
        sum(s["files"] for s in symbols.values()),
    ])


def write_all_strategies_sheet(ws: Worksheet, results: dict[str, dict[str, SymbolStats]]) -> None:
    """Overview sheet: total signals per symbol across strategies plus one column per strategy."""
    strategies = [s for s in results if results[s]]
    all_symbols = sorted({sym for s in strategies for sym in results[s]})
    headers = ["Symbol", "Total Signals", "Long", "Short", "Strategies With Signals"] + strategies
    write_header(ws, headers, [12, 14, 8, 8, 24] + [max(14, len(s) + 2) for s in strategies])

    rows = []
    for sym in all_symbols:
        per = []
        for s in strategies:
            st = results[s].get(sym)
            per.append(st["signals"] if st else None)  # blank = symbol not run for that strategy
        total = sum(v for v in per if v)
        longs = sum(results[s][sym]["long"] for s in strategies if sym in results[s])
        shorts = sum(results[s][sym]["short"] for s in strategies if sym in results[s])
        active = sum(1 for v in per if v)
        rows.append([sym, total, longs, shorts, active] + per)
    rows.sort(key=lambda r: (-r[1], r[0]))

    if not rows:
        ws["A2"] = "No indicator files found"
        return
    next_row = write_rows(ws, rows, zero_col_index=1)
    totals = [sum(r[i] or 0 for r in rows) for i in range(1, len(headers))]
    totals[3] = None  # "Strategies With Signals" has no meaningful total
    write_total_row(ws, next_row, "TOTAL", totals)

    note_row = next_row + 2
    ws.cell(row=note_row, column=1,
            value="Highlighted rows: no signals in any strategy. "
                  "A blank strategy cell means that symbol had no indicator files for it.")


def create_excel(results: dict[str, dict[str, SymbolStats]], path: str) -> None:
    """Writes the overview sheet and one sheet per strategy to `path`."""
    wb = Workbook()
    ws = wb.active
    ws.title = "All Strategies"
    write_all_strategies_sheet(ws, results)
    for strategy, symbols in results.items():
        write_strategy_sheet(wb, strategy, symbols)
    wb.save(path)


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
def main() -> None:
    """Count signals per symbol for each strategy and write the Excel report."""
    config = ConfigLoader.load_or_exit()
    excel_name = config.reports.symbol_report.excel_name
    args = parse_args(excel_name)
    log_ind_dir = str(config.paths.log_ind_dir)
    out_dir = str(config.paths.out_dir)
    if args.extra_dir:
        log_ind_dir = os.path.join(log_ind_dir, args.extra_dir)
        out_dir = os.path.join(out_dir, args.extra_dir)
    folders = split_list(args.folders, "--folders")
    indicator_dirs = [os.path.join(log_ind_dir, f) for f in folders] or [log_ind_dir]
    for d in indicator_dirs:
        if not os.path.isdir(d):
            print(f"Warning: indicator directory not found: {d}")
    strategies = split_list(args.strategies, "--strategies") or list(config.strategy_names)

    results = {s: count_signals(s, indicator_dirs, recursive=args.recursive) for s in strategies}

    # Console summary across all strategies
    totals = {}
    for symbols in results.values():
        for sym, st in symbols.items():
            totals[sym] = totals.get(sym, 0) + st["signals"]
    print()
    print(f"{'Symbol':<10} {'Signals':>8}")
    print("-" * 19)
    for sym, n in sorted(totals.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"{sym:<10} {n:>8}")
    zero = sorted(sym for sym, n in totals.items() if n == 0)
    if zero:
        print(f"\nNo signals in any strategy ({len(zero)}): {', '.join(zero)}")

    out_path = args.excel or os.path.join(out_dir, excel_name)
    out_dir = os.path.dirname(out_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    create_excel(results, out_path)
    print(f"\nExcel report saved to {out_path}")


if __name__ == "__main__":
    main()
