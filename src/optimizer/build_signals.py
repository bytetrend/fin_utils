#!/usr/bin/env python3
"""
build_signals.py - merge AtsFastReversal signal CSV logs (one or many symbols) into
ONE consolidated file with one record per signal and its next N closes.

Input log format (what the strategy writes today):
  * a header row (may repeat many times in the same file, may be missing for a batch)
  * a row with SignalSent = 1 / -1  -> the signal
  * following rows with SignalSent = 0 -> the closes of the next bars
  * rows are in time order inside each file; batches can overlap (a new signal can
    start before the previous batch's 20 bars are done)

Because overlapping batches are possible, forward closes are NOT taken from "the rows
after the signal row". They are rebuilt from the per-bar close series of the same
Symbol + BarDate: close(BarNumber + k) for k = 1..N. A missing bar becomes null.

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


def read_file(path, stats):
    """Yield dict records. Re-reads the header every time a header row appears."""
    header = None
    stem = os.path.splitext(os.path.basename(path))[0]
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
            yield rec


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
        "SignalSent": sig,
        "Close": close,
        "computertime": rec.get("computertime", ""),
        "ind": {k: num(rec.get(k)) for k in IND_FIELDS if k in rec},
        "flags": {k: int(float(rec[k])) for k in FLAG_FIELDS if k in rec and rec[k] != ""},
    }


def r4(x):
    return None if x is None else round(x, 4) + 0.0  # "+ 0.0" turns -0.0 into 0.0


def build_signals(files, horizon, stats):
    by_day = defaultdict(list)  # (symbol, date) -> rows in file order
    for path in files:
        for rec in read_file(path, stats):
            r = parse_row(rec)
            if r is None:
                stats["unparsable_rows"] += 1
                continue
            by_day[(r["Symbol"], r["BarDate"])].append(r)
            stats["data_rows"] += 1

    signals, seen = [], set()
    for (sym, date), rows in by_day.items():
        closes = {}
        for r in rows:  # last close seen for each bar = the bar's close
            closes[r["BarNumber"]] = r["Close"]
        groups = OrderedDict()
        for r in rows:
            if r["SignalSent"] != 0:
                groups.setdefault((r["BarNumber"], r["SignalSent"]), []).append(r)
        for (bar, sg), g in groups.items():
            key = (sym, date, bar, sg)
            if key in seen:  # same signal present in two files
                stats["duplicate_signals"] += 1
                continue
            seen.add(key)
            first, last = g[0], g[-1]
            # entry price = first tick of the signal bar; indicators = last signal tick of
            # that bar (the CVD values are fuller than on the very first tick of a new bar)
            fwd = [closes.get(bar + k) for k in range(1, horizon + 1)]
            atr = last["ind"].get("AvgATR")
            rets = []
            for c in fwd:
                if c is None or not atr or atr <= 0:
                    rets.append(None)
                else:
                    rets.append(sg * (c - first["Close"]) / atr)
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
                "id": "%s-%s-%d" % (sym, date, bar),
                "symbol": sym,
                "date": date,
                "time": first["BarTime"],
                "bar": bar,
                "direction": "long" if sg > 0 else "short",
                "signal": sg,
                "tick_first": first["Tick"],
                "tick_last": last["Tick"],
                "interval": first["Interval"],
                "entry_close": first["Close"],
                "atr": atr,
                "indicators": ind,
                "derived": {k: r4(v) for k, v in derived.items()},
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
            "notes": "fwd_ret_atr = direction*(close[k]-entry_close)/AvgATR (positive = in the signal's favor)",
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
        print("symbols           : %d" % len(meta["symbols"]))
        print("output            : %s" % output_path)

    if not wrote:
        sys.exit("No input files matched AtsSlowReversal, AtsFastReversal, or AtsTrendAcceleration.")


if __name__ == "__main__":
    main()