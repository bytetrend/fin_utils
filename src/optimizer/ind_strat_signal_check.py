#!/usr/bin/env python3
"""
ind_strat_signal_check.py - did the strategy receive every signal the indicator sent?

Matches each indicator signal (one row per signal in <log>-trigger.csv, C:\\Invest\\logs\\ind) with the strategy's
signals log (<LogPath>-<date>-signals.csv, C:\\Invest\\logs\\signal: one row per tick while the strategy is flat and holds
a pending signal) on Symbol, Interval, date, signal bar and direction, and explains every signal that did not arrive.

Each indicator signal gets one status:
  received_traded      in the strategy's signals log and a trade was opened on it (trades log SignalBar)
  received_not_traded  in the signals log but no trade; reason: after_entry_cutoff (bar time >= --entry-cutoff)
                       or not_filled (entry order not filled / price condition not met)
  blocked_in_trade     not received; a position from an earlier signal was open on that bar (by design: one position)
  blocked_pending      not received; an earlier signal was still pending (MaxBarsFromSignal + 1 bars, by design)
  no_strategy_output   not received; the strategy wrote nothing at all for that chart and day
                       (not on the chart, disabled by an error, or never calculated) -> check the MultiCharts Events Log
  missed               not received and none of the above -> the real problem (load, file errors, logic)

The health figure is   received / (received + missed)   per chart; it should be close to 100%.
blocked_* and no_strategy_output are reported separately because they are not lost by the signal hand-over.

Usage
  python ind_strat_signal_check.py --strategy AtsTrendAcceleration
  python ind_strat_signal_check.py --strategy AtsSlowReversal --ind-dir D:\\logs\\ind --signal-dir D:\\logs\\signal -r
         [--entry-cutoff 15:15] [--pending-bars 2] [--out C:\\Invest\\logs\\merged]
Output: <out>\\<Strategy>-signal_pickup.csv (one row per indicator signal) and
        <out>\\<Strategy>-signal_pickup_by_chart.csv (one row per chart), plus a console summary.
Needs pandas.
"""
import argparse, glob, os, re, sys
import numpy as np
import pandas as pd

from log_schema import LogSuffix
from settings import ConfigLoader


def files(folder: str, pattern: str, recursive: bool) -> list[str]:
    """Sorted paths matching `pattern` in `folder` (and below it when recursive)."""
    return sorted(glob.glob(os.path.join(folder, '**' if recursive else '', pattern), recursive=recursive))


def chart_from_name(path: str, strategy: str) -> tuple[str | None, int | None]:
    """<Strategy>-<Symbol>-<BarType>-<Interval>-... -> (symbol, interval)"""
    parts = os.path.basename(path)[len(strategy) + 1:].split('-')
    try:
        return parts[0], int(parts[2])
    except (IndexError, ValueError):
        return None, None


def date_from_name(path: str) -> str | None:
    """YYYYMMDD run date in a strategy log name (...-<date>-[<time>-]signals|trades|orders|legs.csv), else None."""
    m = re.search(r'-(\d{8})-(?:\d{6}-)?(?:signals|trades|orders|legs)\.csv$', os.path.basename(path))
    return m.group(1) if m else None


def read_csv_any(path: str) -> pd.DataFrame | None:
    """Read a log that may repeat its header or miss it at the top; None for an empty file. All cells stay str."""
    with open(path, encoding='latin-1') as f:
        lines = [l.rstrip('\r\n') for l in f if l.strip()]
    if not lines:
        return None
    head = lines[0].split(',')
    rows = [l.split(',') for l in lines[1:] if l.split(',')[0] != head[0]]
    rows = [r[:len(head)] + [''] * (len(head) - len(r)) for r in rows]
    return pd.DataFrame(rows, columns=head)


def load_indicator(ind_dir: str, strategy: str, recursive: bool) -> pd.DataFrame:
    """One row per indicator signal from the <log>-trigger.csv files; exits when there are none."""
    out = []
    for p in files(ind_dir, f'{strategy}-*{LogSuffix.TRIGGER}', recursive):
        d = read_csv_any(p)
        if d is None or 'SignalSent' not in d:
            continue
        sym, iv = chart_from_name(p, strategy)
        d = d[d.SignalSent.isin(['1', '-1'])]
        out.append(pd.DataFrame({
            'symbol': d.Symbol if 'Symbol' in d else sym,
            'interval': pd.to_numeric(d.Interval, errors='coerce').fillna(iv).astype(int) if 'Interval' in d else iv,
            'date': d.BarDate.astype(str), 'time': d.BarTime, 'bar': pd.to_numeric(d.BarNumber).astype(int),
            'dir': pd.to_numeric(d.SignalSent).astype(int), 'trigger_file': os.path.basename(p)}))
    if not out:
        sys.exit(f'No {strategy}-*{LogSuffix.TRIGGER} files in {ind_dir}')
    s = pd.concat(out, ignore_index=True)
    # the same chart/day replayed twice: keep the latest run (files sorted, run time in the name)
    return s.drop_duplicates(['symbol', 'interval', 'date', 'bar', 'dir'], keep='last')


def load_strategy(signal_dir: str, strategy: str,
                  recursive: bool) -> tuple[pd.DataFrame, pd.DataFrame, set[tuple[str, int | None, str]]]:
    """(signals the strategy received, trades it opened, {(symbol, interval, date) it wrote anything for})."""
    sig: list[pd.DataFrame] = []
    trd: list[pd.DataFrame] = []
    alive: set[tuple[str, int | None, str]] = set()
    for p in files(signal_dir, f'{strategy}-*{LogSuffix.CSV}', recursive):
        name = os.path.basename(p)
        if name.endswith(LogSuffix.PARAMS):
            continue
        sym, iv = chart_from_name(p, strategy)
        day = date_from_name(p)
        if sym and day:
            alive.add((sym, iv, day))  # the strategy wrote something for this chart and day
        if name.endswith(LogSuffix.SIGNALS):
            d = read_csv_any(p)
            if d is None or d.empty:
                continue
            sig.append(pd.DataFrame({
                'symbol': d.Symbol if 'Symbol' in d else sym,
                'interval': pd.to_numeric(d.Interval).astype(int) if 'Interval' in d else iv,
                'date': d.BarDate.astype(str), 'bar': pd.to_numeric(d.SignalBar).astype(int),
                'dir': np.sign(pd.to_numeric(d.EntrySignal)).astype(int),
                'seen_bar': pd.to_numeric(d.BarNumber).astype(int), 'seen_time': d.BarTime}))
        elif name.endswith(LogSuffix.TRADES):
            d = read_csv_any(p)
            if d is None or d.empty:
                continue
            entry_day = pd.to_datetime(d.EntryDate, format='%m/%d/%Y', errors='coerce').dt.strftime('%Y%m%d')
            trd.append(pd.DataFrame({
                'symbol': d.Symbol, 'interval': iv, 'date': entry_day,
                'bar': pd.to_numeric(d.SignalBar).astype(int),
                'exit_bar': pd.to_numeric(d.BarNumber).astype(int),  # bar the trade row was written (exit bar)
                'dir': np.where(d.EntryName.str.startswith('L'), 1, -1)}))
    sig = pd.concat(sig, ignore_index=True) if sig else pd.DataFrame(columns=['symbol', 'interval', 'date', 'bar', 'dir', 'seen_bar', 'seen_time'])
    trd = pd.concat(trd, ignore_index=True) if trd else pd.DataFrame(columns=['symbol', 'interval', 'date', 'bar', 'exit_bar', 'dir'])
    for d in (sig, trd):
        d['symbol'] = d.symbol.astype(str).str.split().str[0]  # GetSymbolName may carry an exchange suffix
    return sig, trd, alive


def classify(ind: pd.DataFrame, sig: pd.DataFrame, trd: pd.DataFrame, alive: set[tuple[str, int | None, str]],
             cutoff: str, pending_bars: int) -> pd.DataFrame:
    """Each indicator signal with its status (received_traded, ..., missed) and reason; see the module doc.

    O(n) merges plus one pass over the signals; the per-chart lookups are dicts built once.
    """
    key = ['symbol', 'interval', 'date', 'bar', 'dir']
    first = sig.sort_values(['seen_bar']).groupby(key, as_index=False).first()
    s = ind.merge(first, on=key, how='left')
    s['received'] = s.seen_bar.notna()
    s['traded'] = pd.MultiIndex.from_frame(s[key]).isin(pd.MultiIndex.from_frame(trd[key])) if len(trd) else False
    s['status'] = ''
    s['reason'] = ''
    tr_by_chart = {k: g for k, g in trd.groupby(['symbol', 'interval', 'date'])} if len(trd) else {}
    rec_by_chart = {k: g.bar.values for k, g in s[s.received].groupby(['symbol', 'interval', 'date'])}
    for i, r in s.iterrows():
        ck = (r.symbol, r.interval, r.date)
        if r.received:
            if r.traded:
                s.at[i, 'status'] = 'received_traded'
            else:
                s.at[i, 'status'] = 'received_not_traded'
                s.at[i, 'reason'] = 'after_entry_cutoff' if str(r.time)[:5] >= cutoff else 'not_filled'
            continue
        t = tr_by_chart.get(ck)
        if t is not None and ((t.bar < r.bar) & (t.exit_bar >= r.bar)).any():
            s.at[i, 'status'] = 'blocked_in_trade'
        elif ck in rec_by_chart and ((rec_by_chart[ck] < r.bar) & (rec_by_chart[ck] >= r.bar - pending_bars)).any():
            s.at[i, 'status'] = 'blocked_pending'
        elif ck not in alive:
            s.at[i, 'status'] = 'no_strategy_output'
        else:
            s.at[i, 'status'] = 'missed'
    return s


def main() -> None:
    """Classify every indicator signal of one strategy and write the per-signal and per-chart CSVs."""
    config = ConfigLoader.load_or_exit()
    paths, check = config.paths, config.reports.signal_check
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--strategy', required=True, choices=config.strategy_names)
    ap.add_argument('--ind-dir', default=str(paths.log_ind_dir), help=f'default {paths.log_ind_dir}')
    ap.add_argument('--signal-dir', default=str(paths.log_signal_dir), help=f'default {paths.log_signal_dir}')
    ap.add_argument('--out', default=str(paths.out_dir), help=f'default {paths.out_dir}')
    ap.add_argument('-r', '--recursive', action='store_true')
    ap.add_argument('--entry-cutoff', default=check.entry_cutoff,
                    help=f'strategy entry cutoff HH:MM (SessionEntryMinutesLimit, default {check.entry_cutoff})')
    ap.add_argument('--pending-bars', type=int, default=check.pending_bars,
                    help=f'bars a received signal blocks new ones (MaxBarsFromSignal + 1, default {check.pending_bars})')
    ConfigLoader.add_env_argument(ap)
    a = ap.parse_args()

    ind = load_indicator(a.ind_dir, a.strategy, a.recursive)
    sig, trd, alive = load_strategy(a.signal_dir, a.strategy, a.recursive)
    s = classify(ind, sig, trd, alive, a.entry_cutoff, a.pending_bars)

    # strategy signals with no indicator trigger row (trigger row lost, or different runs mixed)
    key = ['symbol', 'interval', 'date', 'bar', 'dir']
    orphan = sig.drop_duplicates(key).merge(ind[key], on=key, how='left', indicator=True)
    orphan = (orphan._merge == 'left_only').sum()

    order = ['received_traded', 'received_not_traded', 'blocked_in_trade', 'blocked_pending', 'no_strategy_output', 'missed']
    by = s.groupby(['symbol', 'interval']).status.value_counts().unstack(fill_value=0).reindex(columns=order, fill_value=0)
    rec = by.received_traded + by.received_not_traded
    by.insert(0, 'signals', by.sum(axis=1))
    by['pickup_pct'] = (100 * rec / (rec + by.missed)).round(1)
    by['days'] = s.groupby(['symbol', 'interval']).date.nunique()
    by['days_no_strategy_output'] = s[s.status == 'no_strategy_output'].groupby(['symbol', 'interval']).date.nunique()
    by = by.fillna({'days_no_strategy_output': 0}).astype({'days_no_strategy_output': int})

    os.makedirs(a.out, exist_ok=True)
    s.to_csv(os.path.join(a.out, f'{a.strategy}-signal_pickup.csv'), index=False)
    by.to_csv(os.path.join(a.out, f'{a.strategy}-signal_pickup_by_chart.csv'))

    tot = s.status.value_counts().reindex(order, fill_value=0)
    r_all = tot.received_traded + tot.received_not_traded
    print(f'{a.strategy}: {len(s)} indicator signals, {s.symbol.nunique()} symbols, {s.date.nunique()} days')
    for k in order:
        print(f'  {k:<22}{tot[k]:>7}  {100 * tot[k] / len(s):5.1f}%')
    nt = s[s.status == 'received_not_traded'].reason.value_counts()
    if len(nt):
        print('  received_not_traded reasons:', nt.to_dict())
    print(f'  PICKUP (received / (received + missed)): {100 * r_all / max(r_all + tot.missed, 1):.1f}%')
    print(f'  strategy signals with no indicator trigger row: {orphan}')
    low = by[(by.pickup_pct < 90) | (by.no_strategy_output > 0)]
    if len(low):
        print('\nCharts to check (pickup < 90% or days without strategy output):')
        print(low.to_string())
    print('\nWrote', os.path.join(a.out, f'{a.strategy}-signal_pickup.csv'), 'and -signal_pickup_by_chart.csv')


if __name__ == '__main__':
    main()
