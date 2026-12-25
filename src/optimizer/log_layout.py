"""Helpers for indicator-log CSVs whose non-signal rows were written one column off.

Shared by merge_trades.py and symbol_signal_report.py (formerly lived in build_signals.py).
"""

CVD_SHIFT = [("CVDSpeedPct", "SignalSent"), ("CVDDeltaPct", "CVDSpeedPct"),
             ("CVDAcelPct", "CVDDeltaPct"), ("CVDAcelPct_1", "CVDAcelPct")]  # (true field, column it sits in)


def is_signal_value(x):
    return str(x).strip() in ("1", "-1", "1.0", "-1.0", "1.00", "-1.00")


def detect_shift(recs):
    """True if the file's non-signal rows are written one column off.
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
