import argparse
import csv
import glob
import os
from collections import defaultdict
from datetime import datetime

LOG_SIGNAL_DIR = r"C:\Invest\logs\signal"
OUT_DIR = r"C:\Invest\logs\merged"
STRATEGIES = ["AtsSlowReversal", "AtsFastReversal", "AtsTrendAcceleration"]


def parse_args():
    parser = argparse.ArgumentParser(description="Merge trade and order CSV files.")
    parser.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="Search for matching CSV files recursively under LOG_SIGNAL_DIR.",
    )
    parser.add_argument(
        "--extra-dir",
        "--extra_dir",
        dest="extra_dir",
        help="Append this subdirectory to the signal and output directories.",
    )
    parser.add_argument(
        "--folders",
        help="Comma-separated subdirectories under the signal directory.",
    )
    return parser.parse_args()


def find_csv_files(base_dir, filename_pattern, recursive=False):
    if not os.path.isdir(base_dir):
        return []
    if recursive:
        pattern = os.path.join(base_dir, "**", filename_pattern)
    else:
        pattern = os.path.join(base_dir, filename_pattern)
    return sorted(glob.glob(pattern, recursive=recursive))


def sanitize_fieldnames(fieldnames):
    return [str(name).strip() for name in (fieldnames or []) if name is not None and str(name).strip()]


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


def symbol_from_filename(path):
    parts = os.path.basename(path).split("-")
    return parts[1] if len(parts) > 1 else ""


def order_key(symbol, row):
    return (
        symbol,
        normalize_date(row.get("BarDate", "")),
        normalize_bar(row.get("SignalBar", "")),
    )


def load_orders(strategy, recursive=False, directories=None):
    orders_by_key = defaultdict(list)
    order_fields = []
    signal_dirs = directories or [LOG_SIGNAL_DIR]
    files = []
    for directory in signal_dirs:
        files.extend(
            find_csv_files(directory, f"{strategy}-*-orders.csv", recursive=recursive)
        )

    for path in files:
        symbol = symbol_from_filename(path)
        with open(path, newline="", encoding="utf-8") as order_file:
            reader = csv.DictReader(order_file)
            for field in sanitize_fieldnames(reader.fieldnames):
                if field not in order_fields:
                    order_fields.append(field)
            for row in reader:
                clean_row = {key: value for key, value in row.items() if key is not None and str(key).strip()}
                orders_by_key[order_key(symbol, clean_row)].append(clean_row)

    return orders_by_key, order_fields


def process_strategy(strategy, recursive=False, directories=None):
    signal_dirs = directories or [LOG_SIGNAL_DIR]
    orders_by_key, order_fields = load_orders(
        strategy, recursive=recursive, directories=signal_dirs
    )
    trade_files = []
    for directory in signal_dirs:
        trade_files.extend(
            find_csv_files(directory, f"{strategy}-*-trades.csv", recursive=recursive)
        )
    trade_fields = []
    merged_rows = []

    for path in trade_files:
        symbol = symbol_from_filename(path)
        with open(path, newline="", encoding="utf-8") as trade_file:
            reader = csv.DictReader(trade_file)
            for field in sanitize_fieldnames(reader.fieldnames):
                if field not in trade_fields:
                    trade_fields.append(field)
            for row in reader:
                trade_row = {key: value for key, value in row.items() if key is not None and str(key).strip()}
                key = (
                    symbol,
                    normalize_date(trade_row.get("EntryDate", "")),
                    normalize_bar(trade_row.get("SignalBar", "")),
                )
                matching_orders = orders_by_key.get(key, [])
                if not matching_orders:
                    merged_rows.append((trade_row, {}))
                    continue

                for index, order_row in enumerate(matching_orders):
                    merged_rows.append((trade_row if index == 0 else {}, order_row))

    if not trade_files:
        print(f"No trade files found for strategy {strategy}")
        return

    output_fields = list(trade_fields)
    output_fields.extend(f"order_{field}" for field in order_fields)
    output_path = os.path.join(OUT_DIR, f"{strategy}-trade-order-merge.csv")
    with open(output_path, "w", newline="", encoding="utf-8") as output_file:
        writer = csv.DictWriter(output_file, fieldnames=output_fields, extrasaction="ignore")
        writer.writeheader()
        for trade_row, order_row in merged_rows:
            output_row = dict(trade_row)
            output_row.update({f"order_{field}": value for field, value in order_row.items()})
            writer.writerow(output_row)

    print(f"Wrote {len(merged_rows)} merged rows to {output_path}")


if __name__ == "__main__":
    args = parse_args()
    if args.extra_dir:
        LOG_SIGNAL_DIR = os.path.join(LOG_SIGNAL_DIR, args.extra_dir)
        OUT_DIR = os.path.join(OUT_DIR, args.extra_dir)
    folders = [folder.strip() for folder in args.folders.split(",")] if args.folders else []
    if any(not folder for folder in folders):
        raise SystemExit("--folders must contain a comma-separated list of non-empty folder names.")
    signal_dirs = [os.path.join(LOG_SIGNAL_DIR, folder) for folder in folders] or [LOG_SIGNAL_DIR]
    os.makedirs(OUT_DIR, exist_ok=True)
    for strategy_name in STRATEGIES:
        process_strategy(
            strategy_name,
            recursive=args.recursive,
            directories=signal_dirs,
        )
    print("Done")