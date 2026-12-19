#!/usr/bin/env python3
"""
build_signals.py - merge AtsFastReversal signal CSV logs (one or many symbols) into
ONE consolidated file with one record per signal and its next N closes.

Input log format (what the strategy writes today):
  * a header row (may repeat many times in the same file, may be missing for a batch)
  * a row with SignalSent = 1 / -1  -> the signal
  * following rows with SignalSent = 0 -> the closes of the next bars
    ONLY exactly +1 / -1 is treated as a signal, everything else is just a bar close.
  * KNOWN INDICATOR BUG (Dec 2026 logs): rows that are not +/-1 signal rows are written
    WITHOUT the SignalSent value, so from that column on they are shifted one place:
        header:  SignalSent  CVDSpeedPct  CVDDeltaPct  CVDAcelPct    CVDAcelPct_1
        actual:  Speed       Delta        Accel        Accel_1       Accel_1 (again)
    The layout is detected per file (Accel_1 of bar n == "CVDDeltaPct" column of bar
    n-1) and those rows are read back into the right fields. Files written correctly
    are left alone.
  * indicator values for a signal come from the LAST row of the signal bar that still
    shows the setup (BasicSetup == direction), whichever layout it was written in;
    the entry price is still the first tick of the signal bar.
  * rows are in time order inside each file; batches can overlap (a new signal can
    start before the previous batch's 20 bars are done)

Because overlapping batches are possible, forward closes are NOT taken from "the rows
after the signal row". They are rebuilt from the per-bar close series of the same
Symbol + BarDate + Interval: close(BarNumber + k) for k = 1..N. A missing bar becomes null.

Usage
  python build_signals.py                         # C:\\Invest\\logs\\ind -> C:\\Invest\\logs\\merged (.json)
  python build_signals.py C:\\Invest\\logs\\ind -r -o C:\\Invest\\logs\\signals
  python build_signals.py C:\\Invest\\logs\\ind -o C:\\Invest\\logs\\signals\\output.json --pretty
  python build_signals.py logs_dir another_dir/*.csv -o signals_all.json --pretty
  python build_signals.py "logs\\*.csv" -o signals_all.csv          # wide, 1 row per signal
  python build_signals.py "logs\\*.csv" -o signals_all.parquet      # needs pandas+pyarrow

Without -o, JSON files are written to C:\\Invest\\logs\\merged. With -o, pass an output
folder or a filename; a filename extension chooses .jsonl | .json | .csv | .parquet
(default .json). Output files are named <STRATEGY>-signals.<ext>. Only the Python
standard library is needed (except parquet).
"""
import argparse
import csv
import glob
import json
import os
import sys
from collections import OrderedDict, defaultdict

from optimizer_constants import STRATEGIES

LOG_IND_DIR = r"C:\Invest\logs\ind"
OUT_DIR = r"C:\Invest\logs\merged"

IND_FIELDS = [
    "CVDSpeedPct", "CVDDeltaPct", "CVDAcelPct", "CVDAcelPct_1", "DeltaATRs",
    "AvgATR", "BarATR", "TrendBarCount", "Angle", "PipSpeed", "PipSpeedNorm",
    "PipSpeedAcel", "PipSpeedAcelNorm", "ATRsFromHma", "DeltaPips",
    "PipSpeedTrendPct", "HMAGapStdDev", "HMAGapMean", "HMAGapCV",
]
FLAG_FIELDS = ["C%d" % i for i in range(1, 14)]  # C1..C13 (missing ones are skipped)


# --------------------------------------------------------------------------- reading
def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def expand_inputs(items, exclude=None, recursive=False):
    files = []
    for it in items:
        if os.path.isdir(it):
            if recursive:
                files += glob.glob(os.path.join(it, "**", "*.csv"), recursive=True)
            else:
                files += glob.glob(os.path.join(it, "*.csv"))
        else:
            hits = glob.glob(it, recursive=recursive)
            files += hits if hits else ([it] if os.path.exists(it) else [])
    out, seen = [], set()
    ex = os.path.abspath(exclude) if exclude else None
    for f in sorted(files):
        a = os.path.abspath(f)
        if a in seen or a == ex:
            continue
        seen.add(a)
        out.append(f)
    return out


def strategy_from_path(path):
    name = os.path.basename(path)
    return next((strategy for strategy in STRATEGIES if name.startswith(strategy + "-")), None)


def resolve_output(out, input_files):
    supported = {".jsonl", ".json", ".csv", ".parquet"}
    ext = ".json"
    output_dir = None

    if out:
        out_abs = os.path.abspath(out)
        out_ext = os.path.splitext(out_abs)[1].lower()
        if os.path.isdir(out_abs) or not out_ext:
            output_dir = out_abs
        elif out_ext in supported:
            ext = out_ext
            output_dir = os.path.dirname(out_abs)
        else:
            sys.exit("Unsupported output extension %r (use .jsonl .json .csv .parquet)" % out_ext)

    if output_dir is None:
        output_dir = OUT_DIR

    os.makedirs(output_dir, exist_ok=True)
    return output_dir, ext


def interval_from_path(path):
    """Bar interval from a log name like AtsFastReversal-AAPL-1-10-...csv (ChartName =
    Symbol-BarType-BarInterval). Returns None when the name doesn't follow that pattern."""
    parts = os.path.splitext(os.path.basename(path))[0].split("-")
    try:
        return int(parts[3])
    except (IndexError, ValueError):
        return None


def read_file(path, stats):
    """Yield dict records. Re-reads the header every time a header row appears."""
    header = None
    stem = os.path.splitext(os.path.basename(path))[0]
    file_interval = interval_from_path(path)
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for row in csv.reader(line.replace("\0", "") for line in fh):  # tolerate NUL bytes from interrupted writes
            if not row or not any(c.strip() for c in row):
                continue
            if row[0].strip() in ("Symbol", "BarDate"):
                header = [h.strip() for h in row]
                stats["header_rows"] += 1
                continue
            if header is None:
                stats["rows_before_header"] += 1
                continue
            if len(row) != len(header):
                stats["bad_width_rows"] += 1
                continue
            rec = dict(zip(header, row))
            if "Symbol" not in rec:
                rec["Symbol"] = stem
                stats["symbol_from_filename"] = True
            if rec.get("Interval") in (None, "") and file_interval is not None:
                rec["Interval"] = file_interval
                stats["interval_from_filename"] = True
            yield rec


# --------------------------------------------------------------------------- layout fix
CVD_SHIFT = [("CVDSpeedPct", "SignalSent"), ("CVDDeltaPct", "CVDSpeedPct"),
             ("CVDAcelPct", "CVDDeltaPct"), ("CVDAcelPct_1", "CVDAcelPct")]  # (true field, column it sits in)


def is_signal_value(x):
    return str(x).strip() in ("1", "-1", "1.0", "-1.0", "1.00", "-1.00")


def detect_shift(recs):
    """True if the file's non-signal rows are written one column off (see module doc).
    Test: on consecutive non-signal bars, does the CVDAcelPct_1 column equal the previous
    bar's CVDDeltaPct column (shifted) or its CVDAcelPct column (correct layout)?"""
    need = {"SignalSent", "CVDSpeedPct", "CVDDeltaPct", "CVDAcelPct", "CVDAcelPct_1", "BarNumber"}
    shifted = normal = 0
    prev = None
    for r in recs:
        if not need.issubset(r):
            return False, 0, 0
        if prev is not None and not is_signal_value(r["SignalSent"]) and not is_signal_value(prev["SignalSent"]):
            try:
                if int(float(r["BarNumber"])) == int(float(prev["BarNumber"])) + 1:
                    a1 = float(r["CVDAcelPct_1"])
                    shifted += a1 == float(prev["CVDDeltaPct"])
                    normal += a1 == float(prev["CVDAcelPct"])
            except ValueError:
                pass
        prev = r
    tested = max(shifted, normal)
    return (tested >= 10 and shifted >= 0.9 * tested and shifted > normal), shifted, normal


def unshift(rec):
    """Move a shifted non-signal row's CVD values back into the right fields."""
    raw = dict(rec)
    for true_field, column in CVD_SHIFT:
        rec[true_field] = raw[column]
    rec["SignalSent"] = "0"
    return rec


# --------------------------------------------------------------------------- building
def parse_row(rec):
    try:
        bar = int(float(rec["BarNumber"]))
        sig = int(float(rec["SignalSent"]))
        close = float(rec["Close"])
    except (KeyError, ValueError):
        return None
    return {
        "Symbol": rec["Symbol"].strip(),
        "BarDate": str(rec["BarDate"]).strip(),
        "BarTime": rec.get("BarTime", ""),
        "BarNumber": bar,
        "Tick": int(float(rec["Tick"])) if rec.get("Tick") not in (None, "") else None,
        "Interval": int(float(rec["Interval"])) if rec.get("Interval") not in (None, "") else None,
        "BasicSetup": int(float(rec["BasicSetup"])) if rec.get("BasicSetup") not in (None, "") else None,
        "shifted": rec.get("_shifted", False),
        "SignalSent": sig,
        "Close": close,
        "computertime": rec.get("computertime", ""),
        "ind": {k: num(rec.get(k)) for k in IND_FIELDS if k in rec},
        "flags": {k: int(float(rec[k])) for k in FLAG_FIELDS if k in rec and rec[k] != ""},
    }


def r4(x):
    return None if x is None else round(x, 4) + 0.0  # "+ 0.0" turns -0.0 into 0.0


def build_signals(files, horizon, stats):
    # (symbol, date, interval) -> rows in file order. Interval MUST be part of the key:
    # 10- and 20-tick charts of one symbol can reach the same BarNumbers on the same day,
    # and their closes would overwrite each other.
    by_day = defaultdict(list)
    for path in files:
        recs = list(read_file(path, stats))
        shifted, n_sh, n_ok = detect_shift(recs)
        if shifted:
            stats["files_shifted_layout"] += 1
            for rec in recs:
                if not is_signal_value(rec["SignalSent"]):
                    unshift(rec)
                    rec["_shifted"] = True
                    stats["rows_unshifted"] += 1
        elif n_sh or n_ok:
            stats["files_normal_layout"] += 1
        for rec in recs:
            r = parse_row(rec)
            if r is None:
                stats["unparsable_rows"] += 1
                continue
            if r["Interval"] is None:
                stats["rows_without_interval"] += 1
            by_day[(r["Symbol"], r["BarDate"], r["Interval"])].append(r)
            stats["data_rows"] += 1

    signals, seen = [], set()
    for (sym, date, interval), rows in by_day.items():
        closes = {}
        for r in rows:  # last close seen for each bar = the bar's close
            closes[r["BarNumber"]] = r["Close"]
        groups = OrderedDict()
        for r in rows:
            if r["SignalSent"] in (1, -1):
                groups.setdefault((r["BarNumber"], r["SignalSent"]), []).append(r)
            elif r["SignalSent"] != 0:
                stats["non_signal_values"] += 1  # unexpected after unshifting: a bar close, not a signal
        for (bar, sg), g in groups.items():
            key = (sym, date, interval, bar, sg)
            if key in seen:  # same signal present in two files
                stats["duplicate_signals"] += 1
                continue
            seen.add(key)
            first = g[0]
            # entry price = first tick of the signal bar. Indicators = the LAST row of that
            # bar that still shows the setup (BasicSetup == direction); late-tick rows are
            # often written in the non-signal layout and have the fuller CVD values.
            same_bar = [r for r in rows if r["BarNumber"] == bar and r["BasicSetup"] == sg]
            last = same_bar[-1] if same_bar else g[-1]
            if last is not g[-1]:
                stats["signals_values_from_later_row"] += 1
            fwd = [closes.get(bar + k) for k in range(1, horizon + 1)]
            atr = last["ind"].get("AvgATR")
            rets = []
            for c in fwd:
                if c is None or not atr or atr <= 0:
                    rets.append(None)
                else:
                    rets.append(sg * (c - first["Close"]) / atr)  # sg is exactly +1 / -1 here
            valid = [x for x in rets if x is not None]
            ind = dict(last["ind"])
            spd, acel = ind.get("CVDSpeedPct"), ind.get("CVDAcelPct")
            dlt = ind.get("CVDDeltaPct")
            derived = {
                "SpeedAligned": None if spd is None else sg * spd,
                "AcelAligned": None if acel is None else sg * acel,
                "DeltaAligned": None if dlt is None else sg * dlt,
                "SpeedPlusAcelAligned": None if spd is None or acel is None else sg * (spd + acel),
            }
            signals.append({
                "id": "%s-%s-%d-%s-%s" % (sym, date, bar, interval, "L" if sg > 0 else "S"),
                "symbol": sym,
                "date": date,
                "time": first["BarTime"],
                "bar": bar,
                "direction": "long" if sg > 0 else "short",
                "signal": sg,
                "tick_first": first["Tick"],
                "tick_last": last["Tick"],
                "interval": interval,
                "entry_close": first["Close"],
                "atr": atr,
                "indicators": ind,
                "derived": {k: r4(v) for k, v in derived.items()},
                "values_tick": last["Tick"],
                "values_row_was_shifted": bool(last["shifted"]),
                "flags": last["flags"],
                "fwd_close": fwd,
                "fwd_ret_atr": [r4(x) for x in rets],
                "mfe_atr": r4(max(valid)) if valid else None,
                "mae_atr": r4(min(valid)) if valid else None,
                "bars_available": sum(c is not None for c in fwd),
                "complete": all(c is not None for c in fwd),
            })
    signals.sort(key=lambda s: (s["date"], s["time"], s["symbol"], s["bar"]))
    return signals


# --------------------------------------------------------------------------- writing
def flat_record(s, horizon):
    row = OrderedDict()
    for k in ("id", "symbol", "date", "time", "bar", "direction", "signal",
              "tick_first", "tick_last", "interval", "entry_close", "atr"):
        row[k] = s[k]
    row.update(s["indicators"])
    row.update(s["derived"])
    for k in FLAG_FIELDS:
        row[k] = s["flags"].get(k)
    for i, c in enumerate(s["fwd_close"], 1):
        row["c%d" % i] = c
    for i, c in enumerate(s["fwd_ret_atr"], 1):
        row["r%d" % i] = c
    row["mfe_atr"], row["mae_atr"] = s["mfe_atr"], s["mae_atr"]
    row["bars_available"], row["complete"] = s["bars_available"], int(s["complete"])
    return row


def write_output(signals, path, horizon, pretty, meta):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".jsonl":
        with open(path, "w", encoding="utf-8") as fh:
            for s in signals:
                fh.write(json.dumps(s, separators=(",", ":")) + "\n")
    elif ext == ".json":
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"meta": meta, "signals": signals}, fh,
                      indent=2 if pretty else None,
                      separators=None if pretty else (",", ":"))
    elif ext == ".csv":
        rows = [flat_record(s, horizon) for s in signals]
        cols = list(rows[0].keys()) if rows else []
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
    elif ext == ".parquet":
        import pandas as pd  # optional dependency
        pd.DataFrame([flat_record(s, horizon) for s in signals]).to_parquet(path, index=False)
    else:
        sys.exit("Unsupported output extension %r (use .jsonl .json .csv .parquet)" % ext)


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="*", default=[LOG_IND_DIR],
                    help="CSV files, globs or folders (default: C:\\Invest\\logs\\ind)")
    ap.add_argument("-r", "--recursive", action="store_true",
                    help="Search folders recursively for CSV files")
    ap.add_argument("-o", "--out", default=None,
                    help="output directory or filename; filename extension chooses format (default .json)")
    ap.add_argument("-n", "--horizon", type=int, default=20, help="forward bars per signal (default 20)")
    ap.add_argument("--complete-only", action="store_true",
                    help="drop signals that do not have all forward bars")
    ap.add_argument("--pretty", action="store_true", help="indent .json output")
    a = ap.parse_args()

    files = expand_inputs(a.inputs, exclude=a.out, recursive=a.recursive)
    if not files:
        sys.exit("No input files found.")
    grouped = OrderedDict((strategy, []) for strategy in STRATEGIES)
    unknown_files = []
    for path in files:
        strategy = strategy_from_path(path)
        if strategy:
            grouped[strategy].append(path)
        else:
            unknown_files.append(path)

    output_dir, ext = resolve_output(a.out, files)
    if unknown_files:
        print("WARNING: %d file(s) did not match a known strategy prefix and were skipped" % len(unknown_files))

    wrote = 0
    for strategy, strategy_files in grouped.items():
        if not strategy_files:
            continue
        stats = defaultdict(int)
        signals = build_signals(strategy_files, a.horizon, stats)
        if a.complete_only:
            signals = [s for s in signals if s["complete"]]

        meta = {
            "strategy": strategy,
            "source_files": len(strategy_files),
            "horizon_bars": a.horizon,
            "signals": len(signals),
            "complete_signals": sum(s["complete"] for s in signals),
            "symbols": sorted({s["symbol"] for s in signals}),
            "dates": [min((s["date"] for s in signals), default=None),
                      max((s["date"] for s in signals), default=None)],
            "notes": "Only SignalSent == +1/-1 rows are signals. fwd_ret_atr = direction*(close[k]-entry_close)/AvgATR "
                     "(direction = +1 long / -1 short; positive = in the signal's favor). Forward closes come "
                     "from the same symbol, date AND interval.",
            "build_stats": {k: (int(v) if isinstance(v, (bool, int)) else v) for k, v in stats.items()},
        }
        output_path = os.path.join(output_dir, strategy + "-signals" + ext)
        write_output(signals, output_path, a.horizon, a.pretty, meta)
        wrote += 1

        longs = sum(s["signal"] > 0 for s in signals)
        print("strategy          : %s" % strategy)
        print("files read        : %d" % len(strategy_files))
        print("data rows         : %d (header rows %d, bad-width rows %d, unparsable %d)" % (
            stats["data_rows"], stats["header_rows"], stats["bad_width_rows"], stats["unparsable_rows"]))
        if stats["rows_before_header"]:
            print("WARNING: %d rows appeared before any header and were skipped" % stats["rows_before_header"])
        if stats["symbol_from_filename"]:
            print("WARNING: no Symbol column in some files; the file name was used as the symbol")
        print("signals written   : %d (long %d / short %d), complete %d, duplicates dropped %d" % (
            len(signals), longs, len(signals) - longs, meta["complete_signals"], stats["duplicate_signals"]))
        if stats["files_shifted_layout"]:
            print("layout fix        : %d file(s) had shifted non-signal rows; %d rows read back into the right fields"
                  % (stats["files_shifted_layout"], stats["rows_unshifted"]))
        if stats["signals_values_from_later_row"]:
            print("indicator values  : %d signal(s) took values from a later row of the signal bar"
                  % stats["signals_values_from_later_row"])
        if stats["non_signal_values"]:
            print("note: %d rows had SignalSent other than 0/+1/-1; used as bar closes only" % stats["non_signal_values"])
        if stats["rows_without_interval"]:
            print("WARNING: %d rows had no Interval (no column and none in the file name); "
                  "they are grouped together and could mix charts" % stats["rows_without_interval"])
        print("symbols           : %d" % len(meta["symbols"]))
        print("output            : %s" % output_path)

    if not wrote:
        sys.exit("No input files matched AtsSlowReversal, AtsFastReversal, or AtsTrendAcceleration.")


if __name__ == "__main__":
    main()