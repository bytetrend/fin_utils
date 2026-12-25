"""
Merge strategy trade logs with their order logs (and collect legs / signals logs) - v2, 2026-12-19.

FIX-M1  Orders files that start with a data row instead of the header (written by the old post-exit "Position" block)
        are read with the known orders header. Before, csv.DictReader took the first data row as the header, so every
        order in those files lost its BarDate/SignalBar keys and never matched a trade (17 of 29 trades had no orders),
        and the output got columns named after data values (order_20260904, order_13:09:36, ...).
FIX-M2  Repeated header lines inside a file are skipped; short/long rows are padded/truncated to the header.
FIX-M3  Match key includes the bar interval (and bar type): Symbol, BarType, Interval, Date, SignalBar. The same symbol on
        10- and 20-tick charts has its own BarNumber sequence, so symbol + date + bar could match the wrong chart.
FIX-M4  Old header name CCVDDeltaPct is renamed to CVDDeltaPct, so old and new orders logs share one column.
FIX-M5  Also writes <strategy>-legs.csv (all exit legs, from the strategy's new -legs.csv files) and
        <strategy>-signals.csv (all strategy signal logs, with Symbol/Interval taken from the file name for old files).
FIX-M6  Prints a match report: trades without orders, order groups without a trade, files read without a header.
FIX-M8  Since 2026-12-20 the strategies write one shared <strategy>-signal-params.csv instead of one params file per
        chart. Its rows go into <strategy>-params.csv with Symbol = ALL (older per-chart files keep their chart).
FIX-M7  Also writes <strategy>-params.csv: every strategy params file (FIX-S11) as Name,Value rows with Symbol, BarType,
        Interval and SourceFile, so one file shows the settings each chart ran with.
"""
import argparse
import csv
import glob
import os
from collections import defaultdict
from datetime import datetime

from log_schema import ColumnPrefix, LogRow, LogSuffix
from settings import ConfigLoader

type OrderKey = tuple[str, str, str, str, str]
"""(symbol, bar type, interval, YYYYMMDD date, signal bar) -- matches a trade with its orders."""
type ReadStats = dict[str, list[str]]
"""Per-strategy reading notes, e.g. {"files_without_header": [file names]}."""

ORDERS_HEADER = ("R/T,Shares,Purpose,Type,Name,Market,Limit,Stop,BarDate,BarTime,Close,TickCount,BarNumber,"
                 "SignalBar,BarsInTrade,ExitRevSignal,EntrySignal,CVDDeltaPct,CVDSpeedPct,CVDAcelPct,PipSpeed,"
                 "ATRsFromHma,computertime").split(",")
SIGNALS_HEADER = "BarDate,BarTime,BarNumber,TickCount,SignalBar,EntrySignal,Close,CVDDeltaPct,CVDSpeedPct,CVDAcelPct,PipSpeed,computertime".split(",")
RENAME = {"CCVDDeltaPct": "CVDDeltaPct"}

def parse_args() -> argparse.Namespace:
    """Command line of the script (default folders come from config.toml)."""
    parser = argparse.ArgumentParser(description="Merge trade and order CSV files.")
    parser.add_argument("-r", "--recursive", action="store_true",
                        help="Search for matching CSV files recursively under the signal directory.")
    parser.add_argument("--extra-dir", "--extra_dir", dest="extra_dir",
                        help="Read the logs from this subdirectory of the signal directory. Output always goes to the out directory.")
    parser.add_argument("--folders", help="Comma-separated subdirectories under the signal directory.")
    parser.add_argument("--signal-dir", help="Override [paths] log_signal_dir.")
    parser.add_argument("--out-dir", help="Override [paths] out_dir.")
    ConfigLoader.add_env_argument(parser)
    return parser.parse_args()


def find_csv_files(base_dir: str, filename_pattern: str, recursive: bool = False) -> list[str]:
    """Sorted paths matching `filename_pattern` in `base_dir` (and below it when recursive); [] if missing."""
    if not os.path.isdir(base_dir):
        return []
    pattern = os.path.join(base_dir, "**", filename_pattern) if recursive else os.path.join(base_dir, filename_pattern)
    return sorted(glob.glob(pattern, recursive=recursive))




def normalize_date(value: str | None) -> str:
    """Any of the log date formats as YYYYMMDD; unparsable text is returned stripped."""
    value = (value or "").strip()
    for date_format in ("%Y%m%d", "%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(value, date_format).strftime("%Y%m%d")
        except ValueError:
            continue
    return value


def normalize_bar(value: str | None) -> str:
    """Bar number text without a trailing '.0' ('123.0' -> '123'); other text is returned stripped."""
    value = (value or "").strip()
    try:
        number = float(value)
        if number.is_integer():
            return str(int(number))
    except ValueError:
        pass
    return value


def chart_from_filename(path: str) -> tuple[str, str, str]:
    """<Strategy>-<Symbol>-<BarType>-<Interval>-... -> (symbol, bartype, interval)."""
    parts = os.path.basename(path).split("-")
    if len(parts) < 4:
        return (parts[1] if len(parts) > 1 else "", "", "")
    return parts[1], parts[2], parts[3]


def read_rows(path: str, known_header: list[str], first_field: str,
              stats: ReadStats) -> tuple[list[LogRow], list[str]]:
    """Rows as dicts. Uses the file's header when present, else known_header (FIX-M1). Skips repeated headers."""
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        rows = [r for r in csv.reader(f) if any(c.strip() for c in r)]
    if not rows:
        return [], []
    if rows[0] and rows[0][0].strip() == first_field:
        header = [RENAME.get(h.strip(), h.strip()) for h in rows[0]]
        data = rows[1:]
    else:
        header = list(known_header)
        data = rows
        stats["files_without_header"].append(os.path.basename(path))
    while header and not header[-1]:
        header.pop()  # trailing comma in old headers
    out = []
    for r in data:
        if r and r[0].strip() == first_field:
            continue  # repeated header line (FIX-M2)
        r = (r + [""] * len(header))[:len(header)]
        out.append({h: v.strip() for h, v in zip(header, r) if h})
    return out, header


def load_orders(strategy: str, directories: list[str], recursive: bool,
                stats: ReadStats) -> tuple[dict[OrderKey, list[LogRow]], list[str]]:
    """All order rows of a strategy grouped by OrderKey, plus the union of the orders headers."""
    orders_by_key: defaultdict[OrderKey, list[LogRow]] = defaultdict(list)
    order_fields: list[str] = []
    for directory in directories:
        for path in find_csv_files(directory, f"{strategy}-*{LogSuffix.ORDERS}", recursive):

            symbol, bartype, interval = chart_from_filename(path)
            rows, header = read_rows(path, ORDERS_HEADER, "R/T", stats)
            for field in header:
                if field and field not in order_fields:
                    order_fields.append(field)
            for row in rows:
                key = (symbol, bartype, interval, normalize_date(row.get("BarDate")), normalize_bar(row.get("SignalBar")))
                orders_by_key[key].append(row)

    return orders_by_key, order_fields


def collect(strategy: str, directories: list[str], recursive: bool, pattern: str, first_field: str,
            known_header: list[str], out_name: str, stats: ReadStats, out_dir: str) -> int:
    """Concatenate every <strategy>-*-<pattern> file into one CSV, adding Symbol/BarType/Interval from the file name.

    Returns the number of rows written (0 = no file found, nothing written)."""
    all_rows: list[LogRow] = []
    fields = ["Symbol", "BarType", "Interval"]
    for directory in directories:
        for path in find_csv_files(directory, f"{strategy}-*-{pattern}", recursive):
            if os.path.basename(path).lower() == f"{strategy}{LogSuffix.SIGNAL_PARAMS}".lower():
                symbol, bartype, interval = "ALL", "", ""  # FIX-M8: one shared params file for every chart
            else:
                symbol, bartype, interval = chart_from_filename(path)
            rows, header = read_rows(path, known_header, first_field, stats)
            for h in header:
                if h not in fields:
                    fields.append(h)
            for r in rows:
                r.setdefault("Symbol", symbol); r.setdefault("Interval", interval); r["BarType"] = bartype
                r["SourceFile"] = os.path.basename(path)
                all_rows.append(r)
    if not all_rows:
        return 0
    fields.append("SourceFile")
    with open(os.path.join(out_dir, f"{strategy}-{out_name}"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore"); w.writeheader(); w.writerows(all_rows)
    return len(all_rows)


def process_strategy(strategy: str, directories: list[str], out_dir: str, recursive: bool = False) -> None:
    """Writes <strategy>-trade-order-merge.csv plus the collected -legs, -signals and -params CSVs, then a match report."""
    stats: ReadStats = {"files_without_header": []}
    orders_by_key, order_fields = load_orders(strategy, directories, recursive, stats)
    trade_files = []
    for directory in directories:
        trade_files.extend(find_csv_files(directory, f"{strategy}-*{LogSuffix.TRADES}", recursive))
    if not trade_files:
        print(f"No trade files found for strategy {strategy}")
        return

    trade_fields, merged_rows, used_keys, no_orders = [], [], set(), []
    for path in trade_files:
        symbol, bartype, interval = chart_from_filename(path)
        rows, header = read_rows(path, [], "Symbol", stats)
        for field in header:
            if field not in trade_fields:
                trade_fields.append(field)
        for trade_row in rows:
            trade_row["BarType"], trade_row["Interval"] = bartype, interval
            key = (symbol, bartype, interval, normalize_date(trade_row.get("EntryDate")),
                   normalize_bar(trade_row.get("SignalBar")))
            matching = orders_by_key.get(key, [])
            if not matching:
                no_orders.append(f"{symbol} {interval} {key[3]} SignalBar {key[4]}")
                merged_rows.append((trade_row, {}))
                continue
            used_keys.add(key)
            for index, order_row in enumerate(matching):
                merged_rows.append((trade_row if index == 0 else {}, order_row))


    order_prefix = ColumnPrefix.ORDER.value
    output_fields = trade_fields + ["BarType", "Interval"] + [f"{order_prefix}{field}" for field in order_fields]
    output_path = os.path.join(out_dir, f"{strategy}{LogSuffix.TRADE_ORDER_MERGE}")
    with open(output_path, "w", newline="", encoding="utf-8") as output_file:
        writer = csv.DictWriter(output_file, fieldnames=output_fields, extrasaction="ignore")
        writer.writeheader()
        for trade_row, order_row in merged_rows:
            output_row = dict(trade_row)
            output_row.update({f"{order_prefix}{field}": value for field, value in order_row.items()})
            writer.writerow(output_row)

    legs = LogSuffix.LEGS.removeprefix("-")        # "legs.csv"
    signals = LogSuffix.SIGNALS.removeprefix("-")  # "signals.csv"
    params = LogSuffix.PARAMS.removeprefix("-")    # "params.csv"
    n_legs = collect(strategy, directories, recursive, legs, "Symbol", [], legs, stats, out_dir)
    n_sig = collect(strategy, directories, recursive, signals, "BarDate", SIGNALS_HEADER, signals, stats, out_dir)
    n_par = collect(strategy, directories, recursive, params, "Name", ["Name", "Value"], params, stats, out_dir)
    n_trades = len({id(t) for t, _ in merged_rows if t})
    unused = [k for k in orders_by_key if k not in used_keys and k[4] not in ("", "0")]
    print(f"{strategy}: wrote {len(merged_rows)} merged rows to {output_path}")
    print(f"  trades: {n_trades}, without orders: {len(no_orders)}")
    for t in no_orders:
        print(f"    no orders: {t}")
    print(f"  order groups (chart/date/SignalBar) without a trade: {len(unused)}")
    if stats["files_without_header"]:
        print(f"  files read without a header line (known header used): {len(stats['files_without_header'])}")
        for f in stats["files_without_header"]:
            print(f"    {f}")
    print(f"  legs rows: {n_legs}, strategy signal rows: {n_sig}, strategy params rows: {n_par}")


def main() -> None:
    """Merge trades with orders for every configured strategy."""
    config = ConfigLoader.load_or_exit()
    args = parse_args()
    log_signal_dir = args.signal_dir or str(config.paths.log_signal_dir)
    out_dir = args.out_dir or str(config.paths.out_dir)
    if args.extra_dir:
        log_signal_dir = os.path.join(log_signal_dir, args.extra_dir)
    folders = [folder.strip() for folder in args.folders.split(",")] if args.folders else []
    if any(not folder for folder in folders):
        raise SystemExit("--folders must contain a comma-separated list of non-empty folder names.")
    signal_dirs = [os.path.join(log_signal_dir, folder) for folder in folders] or [log_signal_dir]
    os.makedirs(out_dir, exist_ok=True)
    for strategy_name in config.strategy_names:
        process_strategy(strategy_name, signal_dirs, out_dir, recursive=args.recursive)
    print("Done")


if __name__ == "__main__":
    main()