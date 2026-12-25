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

LOG_SIGNAL_DIR = r"C:\Invest\logs\signal"
OUT_DIR = r"C:\Invest\logs\merged"
STRATEGIES = ["AtsSlowReversal", "AtsFastReversal", "AtsTrendAcceleration"]

ORDERS_HEADER = ("R/T,Shares,Purpose,Type,Name,Market,Limit,Stop,BarDate,BarTime,Close,TickCount,BarNumber,"
                 "SignalBar,BarsInTrade,ExitRevSignal,EntrySignal,CVDDeltaPct,CVDSpeedPct,CVDAcelPct,PipSpeed,"
                 "ATRsFromHma,computertime").split(",")
SIGNALS_HEADER = "BarDate,BarTime,BarNumber,TickCount,SignalBar,EntrySignal,Close,CVDDeltaPct,CVDSpeedPct,CVDAcelPct,PipSpeed,computertime".split(",")
RENAME = {"CCVDDeltaPct": "CVDDeltaPct"}

def parse_args():
    parser = argparse.ArgumentParser(description="Merge trade and order CSV files.")
    parser.add_argument("-r", "--recursive", action="store_true",
                        help="Search for matching CSV files recursively under LOG_SIGNAL_DIR.")
    parser.add_argument("--extra-dir", "--extra_dir", dest="extra_dir",
                        help="Read the logs from this subdirectory of the signal directory. Output always goes to OUT_DIR.")
    parser.add_argument("--folders", help="Comma-separated subdirectories under the signal directory.")
    parser.add_argument("--signal-dir", help="Override LOG_SIGNAL_DIR.")
    parser.add_argument("--out-dir", help="Override OUT_DIR.")
    return parser.parse_args()


def find_csv_files(base_dir, filename_pattern, recursive=False):
    if not os.path.isdir(base_dir):
        return []
    pattern = os.path.join(base_dir, "**", filename_pattern) if recursive else os.path.join(base_dir, filename_pattern)
    return sorted(glob.glob(pattern, recursive=recursive))




def normalize_date(value):
    value = (value or "").strip()
    for date_format in ("%Y%m%d", "%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(value, date_format).strftime("%Y%m%d")
        except ValueError:
            continue
    return value


def normalize_bar(value):
    value = (value or "").strip()
    try:
        number = float(value)
        if number.is_integer():
            return str(int(number))
    except ValueError:
        pass
    return value


def chart_from_filename(path):
    """<Strategy>-<Symbol>-<BarType>-<Interval>-... -> (symbol, bartype, interval)."""
    parts = os.path.basename(path).split("-")
    if len(parts) < 4:
        return (parts[1] if len(parts) > 1 else "", "", "")
    return parts[1], parts[2], parts[3]


def read_rows(path, known_header, first_field, stats):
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


def load_orders(strategy, directories, recursive, stats):
    orders_by_key = defaultdict(list)
    order_fields = []
    for directory in directories:
        for path in find_csv_files(directory, f"{strategy}-*-orders.csv", recursive):

            symbol, bartype, interval = chart_from_filename(path)
            rows, header = read_rows(path, ORDERS_HEADER, "R/T", stats)
            for field in header:
                if field and field not in order_fields:
                    order_fields.append(field)
            for row in rows:
                key = (symbol, bartype, interval, normalize_date(row.get("BarDate")), normalize_bar(row.get("SignalBar")))
                orders_by_key[key].append(row)

    return orders_by_key, order_fields


def collect(strategy, directories, recursive, pattern, first_field, known_header, out_name, stats):
    """Concatenate every <strategy>-*-<pattern> file into one CSV, adding Symbol/BarType/Interval from the file name."""
    all_rows, fields = [], ["Symbol", "BarType", "Interval"]
    for directory in directories:
        for path in find_csv_files(directory, f"{strategy}-*-{pattern}", recursive):
            if os.path.basename(path).lower() == f"{strategy}-signal-params.csv".lower():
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
    with open(os.path.join(OUT_DIR, f"{strategy}-{out_name}"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore"); w.writeheader(); w.writerows(all_rows)
    return len(all_rows)
def process_strategy(strategy, recursive=False, directories=None):
    directories = directories or [LOG_SIGNAL_DIR]
    stats = {"files_without_header": []}
    orders_by_key, order_fields = load_orders(strategy, directories, recursive, stats)
    trade_files = []
    for directory in directories:
        trade_files.extend(find_csv_files(directory, f"{strategy}-*-trades.csv", recursive))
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


    output_fields = trade_fields + ["BarType", "Interval"] + [f"order_{field}" for field in order_fields]
    output_path = os.path.join(OUT_DIR, f"{strategy}-trade-order-merge.csv")
    with open(output_path, "w", newline="", encoding="utf-8") as output_file:
        writer = csv.DictWriter(output_file, fieldnames=output_fields, extrasaction="ignore")
        writer.writeheader()
        for trade_row, order_row in merged_rows:
            output_row = dict(trade_row)
            output_row.update({f"order_{field}": value for field, value in order_row.items()})
            writer.writerow(output_row)

    n_legs = collect(strategy, directories, recursive, "legs.csv", "Symbol", [], "legs.csv", stats)
    n_sig = collect(strategy, directories, recursive, "signals.csv", "BarDate", SIGNALS_HEADER, "signals.csv", stats)
    n_par = collect(strategy, directories, recursive, "params.csv", "Name", ["Name", "Value"], "params.csv", stats)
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


if __name__ == "__main__":
    args = parse_args()
    if args.signal_dir:
        LOG_SIGNAL_DIR = args.signal_dir
    if args.out_dir:
        OUT_DIR = args.out_dir
    if args.extra_dir:
        LOG_SIGNAL_DIR = os.path.join(LOG_SIGNAL_DIR, args.extra_dir)
    folders = [folder.strip() for folder in args.folders.split(",")] if args.folders else []
    if any(not folder for folder in folders):
        raise SystemExit("--folders must contain a comma-separated list of non-empty folder names.")
    signal_dirs = [os.path.join(LOG_SIGNAL_DIR, folder) for folder in folders] or [LOG_SIGNAL_DIR]
    os.makedirs(OUT_DIR, exist_ok=True)
    for strategy_name in STRATEGIES:
        process_strategy(strategy_name, recursive=args.recursive, directories=signal_dirs)
    print("Done")