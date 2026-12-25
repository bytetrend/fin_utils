"""
Strategy signal analysis (AtsFastReversal / AtsSlowReversal / AtsTrendAcceleration) - v4, 2026-12-23.

Usage (preferred, reads the indicator logs directly - no JSON builder needed):
  python analyze_signals.py --logs C:\\Invest\\logs\\ind --strategy AtsSlowReversal [-r] [--split 20261015] [--out DIR]
Legacy (old signals JSON, built from logs written before the 2026-12-19 indicator fixes):
  python analyze_signals.py SIGNALS.json --strategy AtsSlowReversal
Optional for both:
  --trades MERGED.csv   trade summary + day-clustered CI (R uses InitStop when the trades log has it)
  --legs LEGS.csv       exit breakdown per leg (from merge_trade_and_orders.py)
  --sim-target 2 --sim-stop 1.5 --horizon 20
  --extra-dir 1222      also read logs of earlier days: a full path, or a folder inside or next to the --logs folder

What changed in v4 (2026-12-23). The rules, plateau and signals_scored files keep their v3 layout; signals_scored
  has two new columns (cost_atr, sim_net). JSON input now uses the limits and entry rule stored with each signal when there
  are any (v3 always used the LIMITS fallback), so 'Current rule' can differ from v3 there.
  FIX-A8  AtsTrendAcceleration added. Its flags mean something else than in the Reversal strategies: a setup is C2 C3 C7,
          C9 is the CVD acceleration flag (C10 in the Reversal strategies), ATRsFromHma is measured from the SLOW HMA,
          and the entry rule is C8&(C6|C9)&C13, so rules may now contain | and parentheses.
  FIX-A9  With fewer than 5 days the bootstrap clusters by symbol and day. Clustering by day alone gave a zero-width CI
          on one day (oracle_lo = oracle = oracle_hi).
  FIX-A10 Costs: sim_net = sim - cost_atr. cost_atr = round-trip broker cost per share (IB Fixed: 0.005/share, 1.00 minimum
          per order, SEC fee on the sale) + --slippage per side, divided by AvgATR. One entry and one exit order are
          assumed, so trades with partial exits cost more than this.
  FIX-A11 New files: <Strategy>-by_interval.csv (every rule per bar interval), <Strategy>-cvd_grid.csv (every combination of
          the CVDDelta / CVDSpeed / CVDAcel limits, joined as the strategy joins them and with all three required).
          The grid tries many combinations, so the best row on the train days is usually luck: trust a combination only
          if its neighbours are good too and it still holds on the test days.
          With --trades: <Strategy>-trades_scored.csv (each trade with its trigger-tick CVD values) and net P/L.
  FIX-A12 --extra-dir added (one or more folders), like the other scripts of the pipeline. The folders used are printed.

What changed in v3
  FIX-A1  Setups and signals are separate. A setup is a bar where the indicator's basic setup held (BasicSetup = +/-1,
          C1 C2 C4). A signal is a setup where SignalSent fired (C6 & C13 for AtsSlowReversal). The old JSON counted
          every setup as a signal because the old log's SignalSent column held the partial map value.
  FIX-A2  Missing CVD is missing, not zero. New logs leave CVD empty (CVDReady = 0); old logs/JSON with all three
          CVD values exactly 0 are treated as missing. Missing CVD gives NaN aligned values, so threshold rules
          never pass on it and it is reported separately.
  FIX-A3  Values come from the trigger tick (<log>-trigger.csv) when the signal fired, otherwise from the last
          logged tick of the setup in that bar. Entry close = close on that tick.
  FIX-A4  Limits are read from the <log>-params.csv file the indicator writes each run (per row, so runs with
          different settings are each judged by their own limits). LIMITS below is only a fallback for old logs.
  FIX-A5  "Current rule" is the rule the code actually uses (C6 & C13 for AtsSlowReversal), checked against the
          logged SignalSent. The previous C8 C11 C10 C13 rule is kept as "Old rule".
  FIX-A7  Since 2026-12-20 the indicators write ONE shared file per strategy, <Strategy>-ind-params.csv, instead of
          one <log>-params.csv per chart. Lookup order: the log's own <log>-params.csv (older runs), then
          <Strategy>-ind-params.csv in the log's folder, then in the --logs folder, then the LIMITS fallback.
          The shared file is overwritten each run, so keep each run's logs in their own folder if settings change.
  FIX-A6  Forward bars come from the bar-close rows the indicator writes for 20 bars after each setup;
          bar High/Low are used for mfe/mae (mfe20_hl, mae20_hl) next to the close-based versions.

Conventions (unchanged):
  sg = +1 long / -1 short. Aligned values: S=CVDSpeedPct*sg, A0=CVDAcelPct*sg, A1=CVDAcelPct_1*sg,
  M=max(A0,A1), Dl=CVDDeltaPct*sg, P=PipSpeed*sg.
  r_k = sg*(close_k - entry_close)/AvgATR. mfe20/mae20 = best/worst close over 20 bars.
  oracle = best close reached before the close hits -stop ATR. sim = +target / -stop on closes, else bar-20 close.
  adj10/adj20 = r_k minus that day's mean raw move of all setups, re-aligned. CIs = 95% bootstrap clustered by day.
"""
import argparse, glob, json, os, re, warnings
import numpy as np, pandas as pd

try:
    from optimizer_constants import STRATEGIES
except ImportError:  # the script also runs on its own
    STRATEGIES = ['AtsFastReversal', 'AtsSlowReversal']

# Fallback only (old logs without a params file). Names match the indicator variables.
LIMITS = {
    'AtsTrendAcceleration': dict(PipSpeedLimit=0.3, MinATRsFromHma=1.3, MaxATRsFromHma=2.5,
                                 CVDAcelPctLim=30, CVDDeltaPctLim=10, CVDSpeedPctLim=20, EntryRule='C8&(C6|C9)&C13'),
    'AtsFastReversal': dict(PipSpeedLimit=0.6, ATRsFromHmaMinLongLim=0.6, ATRsFromHmaMinShortLim=0.8,
                            ATRsFromHmaMaxLim=1.5, CVDAcelPctLim=30, CVDDeltaPctLim=10, CVDSpeedPctLim=20,
                            EntryRule='C8&C11&C10&C13'),
    'AtsSlowReversal': dict(PipSpeedLimit=0.5, ATRsFromHmaMinLongLim=0.6, ATRsFromHmaMinShortLim=0.7,
                            ATRsFromHmaMaxLim=1.5, CVDAcelPctLim=30, CVDDeltaPctLim=10, CVDSpeedPctLim=20,
                            EntryRule='C6&C13'),
}
PARAM_COLS = ['PipSpeedLimit', 'ATRsFromHmaMinLongLim', 'ATRsFromHmaMinShortLim', 'ATRsFromHmaMaxLim',
              'CVDAcelPctLim', 'CVDDeltaPctLim', 'CVDSpeedPctLim']
TREND = 'AtsTrendAcceleration'  # FIX-A8
SETUP_FLAGS = {TREND: ('C2', 'C3', 'C7')}  # flags that make a basic setup (default C1 C2 C4)
ACC_FLAG = {TREND: 'C9'}  # flag of the CVD acceleration test (default C10)
STRATEGY = None  # set in main
IND_COLS = ['CVDSpeedPct', 'CVDDeltaPct', 'CVDAcelPct', 'CVDAcelPct_1', 'DeltaATRs', 'AvgATR', 'BarATR', 'TrendBarCount',
            'Angle', 'PipSpeed', 'PipSpeedNorm', 'PipSpeedAcel', 'PipSpeedAcelNorm', 'ATRsFromHma', 'ATRsFromSlowHma',
            'DeltaPips', 'PipSpeedTrendPct', 'HMAGapStdDev', 'HMAGapMean', 'HMAGapCV']
TREND_COLS = ['BarATR_1', 'TwoBarTrueRangeVal', 'HMASlowSignal']
FLAGS = ['C1', 'C2', 'C3', 'C4', 'C5', 'C6', 'C7', 'C8', 'C9', 'C10', 'C11', 'C12', 'C13']
rng = np.random.default_rng(0)


# ----------------------------------------------------------------------------------------------------------------
# Loading
# ----------------------------------------------------------------------------------------------------------------
def limit_cols(params, strategy):
    """p_ columns for one row; AtsTrendAcceleration has one pair of ATRsFromHma limits for both sides (FIX-A8)."""
    d = LIMITS[strategy]
    if strategy == TREND:
        lo, hi = (params.get(k, d[k]) for k in ('MinATRsFromHma', 'MaxATRsFromHma'))
        params = {**params, 'ATRsFromHmaMinLongLim': lo, 'ATRsFromHmaMinShortLim': lo, 'ATRsFromHmaMaxLim': hi}
    return {'p_' + c: params.get(c, d.get(c)) for c in PARAM_COLS}


def read_params(path):
    if not os.path.exists(path):
        return None
    p = pd.read_csv(path)
    out = {}
    for n, v in zip(p.Name, p.Value):
        try:
            out[n] = float(v)
        except (TypeError, ValueError):
            out[n] = str(v)
    return out


def read_log(path):
    """Indicator log -> DataFrame. Tolerates repeated header lines and ragged rows."""
    with open(path, encoding='latin-1') as f:
        lines = [l.rstrip('\r\n') for l in f if l.strip()]
    if not lines or not lines[0].startswith('Symbol,'):
        warnings.warn(f'{os.path.basename(path)}: no header, skipped')
        return None
    header = lines[0].split(',')
    rows = [l.split(',') for l in lines[1:] if not l.startswith('Symbol,')]
    rows = [r[:len(header)] + [''] * (len(header) - len(r)) for r in rows]
    df = pd.DataFrame(rows, columns=header)
    for c in df.columns:
        if c not in ('Symbol', 'BarTime', 'computertime'):
            df[c] = pd.to_numeric(df[c].replace('', np.nan), errors='coerce')
    df['_row'] = np.arange(len(df))
    return df


def find_extra_dirs(log_dir, extra, strategy):
    """FIX-A12: 1222 -> <logs>/1222, else <parent>/1222/<name of logs>, else <parent>/1222."""
    root = os.path.abspath(log_dir); parent, name = os.path.split(root); out = []
    for x in extra or []:
        cand = [x] if os.path.isabs(x) else [os.path.join(root, x), os.path.join(parent, x, name), os.path.join(parent, x)]
        ok = [c for c in cand if glob.glob(os.path.join(glob.escape(c), f'{strategy}-*.csv'))]
        if not ok:
            raise SystemExit(f'--extra-dir {x}: no {strategy} indicator logs in any of\n  ' + '\n  '.join(cand))
        out.append(ok[0])
    return out


def setups_from_logs(log_dir, strategy, recursive, horizon, extra=None):
    dirs = find_extra_dirs(log_dir, extra, strategy) + [log_dir]  # --logs last: on a duplicate its rows are kept
    files, seen = [], set()
    for d_ in dirs:
        found = []
        for f in sorted(glob.glob(os.path.join(glob.escape(d_), '**' if recursive else '', f'{strategy}-*.csv'), recursive=recursive)):
            key = os.path.normcase(os.path.abspath(f))
            if not f.endswith(('-trigger.csv', '-params.csv')) and key not in seen:
                seen.add(key); found.append(f)
        print(f'{len(found)} {strategy} log files in {d_}')
        files += found
    shared_root = os.path.join(log_dir, f'{strategy}-ind-params.csv')  # FIX-A7
    if not files:
        raise SystemExit(f'No {strategy} indicator logs found under {log_dir}')
    out, notes = [], {'files': len(files), 'files_no_params': 0, 'files_old_format': 0}
    for fi, path in enumerate(files):
        df = read_log(path)
        if df is None or df.empty:
            continue
        base = path[:-4]
        params = read_params(base + '-params.csv')
        if params is None:  # FIX-A7: shared per-strategy file
            params = read_params(os.path.join(os.path.dirname(path), f'{strategy}-ind-params.csv')) or read_params(shared_root)
            if params is not None:
                notes['files_shared_params'] = notes.get('files_shared_params', 0) + 1
        if params is None:
            notes['files_no_params'] += 1
            params = LIMITS[strategy]
        new_format = 'CVDReady' in df.columns
        if not new_format:
            notes['files_old_format'] += 1
            df['CVDReady'] = ~((df.CVDSpeedPct.fillna(0) == 0) & (df.CVDDeltaPct.fillna(0) == 0)
                               & (df.CVDAcelPct.fillna(0) == 0))
        trig = read_log(base + '-trigger.csv') if os.path.exists(base + '-trigger.csv') else None
        # bar table: last row of each bar = bar close (bar-close rows are written on the last tick)
        bars = df.sort_values('_row').groupby(['BarDate', 'BarNumber']).last()
        st = df[df.BasicSetup.fillna(0) != 0]
        for (d, b), g in st.groupby(['BarDate', 'BarNumber']):
            g = g.sort_values('_row')
            direction = int(np.sign(g.BasicSetup.iloc[-1]))
            fired = bool((g.SignalSent == direction).any()) if new_format else None
            row = g.iloc[-1]; src = 'last_setup_tick'
            if trig is not None:
                t = trig[(trig.BarDate == d) & (trig.BarNumber == b)]
                if len(t):
                    row = t.iloc[0]; src = 'trigger'; fired = True
            fwd = []
            for k in range(1, horizon + 1):
                key = (d, b + k)
                fwd.append((bars.Close.get(key, np.nan), bars.High.get(key, np.nan), bars.Low.get(key, np.nan)))
            r = dict(symbol=row.Symbol, date=str(int(d)), time=row.BarTime, bar=int(b),
                     direction='long' if direction == 1 else 'short', interval=int(row.Interval),
                     entry_close=row.Close, atr=row.AvgATR, tick=int(row.Tick), values_from=src,
                     fired=fired, cvd_ready=bool(row.CVDReady), file=fi)
            r.update({c: row.get(c, np.nan) for c in IND_COLS})
            r.update({'f_' + c: row.get(c, np.nan) for c in FLAGS})
            if strategy == TREND:
                r.update({c: row.get(c, np.nan) for c in TREND_COLS})
            r.update(limit_cols(params, strategy))
            r['entry_rule'] = params.get('EntryRule', LIMITS[strategy]['EntryRule'])
            r['fwd_close'] = [x[0] for x in fwd]; r['fwd_high'] = [x[1] for x in fwd]; r['fwd_low'] = [x[2] for x in fwd]
            out.append(r)
    df = pd.DataFrame(out)
    # a chart/day replayed twice: keep the latest run (files are sorted, latest timestamp last)
    df = df.sort_values('file').drop_duplicates(['symbol', 'date', 'bar', 'interval', 'direction'], keep='last')
    return df, notes


def setups_from_json(path, strategy, horizon):
    sig = [s for p in path for s in json.load(open(p))['signals']]
    rows = []
    for s in sig:
        if abs(s.get('signal', 1)) != 1:
            continue
        if not all(s['flags'].get(c, 1) == 1 for c in SETUP_FLAGS.get(strategy, ('C1', 'C2', 'C4'))):
            continue
        r = {k: s[k] for k in ['id', 'symbol', 'date', 'time', 'bar', 'direction', 'interval', 'entry_close', 'atr']}
        r.update(s['indicators']); r.update({'f_' + k: v for k, v in s['flags'].items()})
        ind = s['indicators']
        if 'cvd_ready' in s:  # JSON from build_signals.py with FIX-B5 (new logs leave missing CVD empty -> null)
            r['cvd_ready'] = bool(s['cvd_ready'])
        else:
            r['cvd_ready'] = not all((ind.get(c) or 0) == 0 for c in ('CVDSpeedPct', 'CVDDeltaPct', 'CVDAcelPct'))
        # JSON from new logs holds only signals that fired; old JSON held every setup
        r['fired'] = True if s.get('values_from') == 'trigger' else None
        r['values_from'] = s.get('values_from', 'json_last_tick')
        p = {**LIMITS[strategy], **(s.get('params') or {})}
        r.update(limit_cols(p, strategy)); r['entry_rule'] = p['EntryRule']
        r['fwd_close'] = s['fwd_close']; r['fwd_high'] = s.get('fwd_high', [np.nan] * len(s['fwd_close']))
        r['fwd_low'] = s.get('fwd_low', [np.nan] * len(s['fwd_close']))
        rows.append(r)
    df = pd.DataFrame(rows)
    return df.drop_duplicates(['symbol', 'date', 'bar', 'interval', 'direction']), {'json': path}


# ----------------------------------------------------------------------------------------------------------------
# Scoring
# ----------------------------------------------------------------------------------------------------------------
def score(df, horizon, target, stop):
    df = df.copy()
    sg = np.where(df.direction == 'long', 1, -1); df['sg'] = sg
    ready = df.cvd_ready.astype(bool)
    for col, src in [('S', 'CVDSpeedPct'), ('A0', 'CVDAcelPct'), ('A1', 'CVDAcelPct_1'), ('Dl', 'CVDDeltaPct')]:
        df[col] = np.where(ready, df[src] * sg, np.nan)
    df['M'] = np.fmax(df.A0, df.A1); df['P'] = df.PipSpeed * sg

    def aligned(lists):
        a = np.full((len(df), horizon), np.nan)
        for i, (lst, e, atr, s) in enumerate(zip(lists, df.entry_close, df.atr, sg)):
            v = np.asarray(lst[:horizon], float)
            a[i, :len(v)] = s * (v - e) / atr if atr and atr > 0 else np.nan
        return a
    R = aligned(df.fwd_close)
    hi = aligned(df.fwd_high); lo = aligned(df.fwd_low)
    best = np.where(sg[:, None] == 1, hi, lo); worst = np.where(sg[:, None] == 1, lo, hi)
    df['complete'] = ~np.isnan(R).any(1)
    for k in range(horizon):
        df[f'r{k+1}'] = R[:, k]
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)
        df['mfe20'] = np.nanmax(R, 1); df['mae20'] = np.nanmin(R, 1)
        df['mfe20_hl'] = np.nanmax(best, 1); df['mae20_hl'] = np.nanmin(worst, 1)
    orc, sim, stopped = [], [], []
    for row in R:
        hit = np.where(row <= -stop)[0]; j = hit[0] if len(hit) else len(row) - 1
        orc.append(np.nanmax(row[:j + 1]) if np.isfinite(row[:j + 1]).any() else np.nan); stopped.append(len(hit) > 0)
        out = row[-1]
        for x in row:
            if x >= target: out = target; break
            if x <= -stop: out = -stop; break
        sim.append(out)
    df['oracle'] = orc; df['sim'] = sim; df['stopped'] = stopped
    for k in (10, 20):
        if k <= horizon:
            raw = df[f'r{k}'] * sg
            df[f'adj{k}'] = df[f'r{k}'] - sg * raw.groupby(df.date).transform('mean')
    return df


def eval_rule(rule, terms):
    """C6&C13, C8&(C6|C9)&C13 ... -> boolean Series. & binds tighter than |."""
    tok = re.findall(r'C\d+|[&|()]', rule)
    if ''.join(tok) != re.sub(r'\s', '', rule):
        raise SystemExit(f'Cannot read EntryRule "{rule}"')

    def expr():
        v = term()
        while tok and tok[0] == '|':
            tok.pop(0); v = v | term()
        return v

    def term():
        v = atom()
        while tok and tok[0] == '&':
            tok.pop(0); v = v & atom()
        return v

    def atom():
        x = tok.pop(0) if tok else ''
        if x == '(':
            v = expr()
            if not tok or tok.pop(0) != ')':
                raise SystemExit(f'Missing ) in EntryRule "{rule}"')
            return v
        if x not in terms:
            raise SystemExit(f'EntryRule "{rule}": {x or "end of rule"} is not a rule this script can rebuild')
        return terms[x]
    v = expr()
    if tok:
        raise SystemExit(f'Cannot read EntryRule "{rule}"')
    return v


def entry_rule_mask(df):
    """The rule the indicator uses for SignalSent, rebuilt from each row's own params."""
    hmin = np.where(df.sg == 1, df.p_ATRsFromHmaMinLongLim, df.p_ATRsFromHmaMinShortLim)
    terms = {
        'C6': df.S >= df.p_CVDSpeedPctLim,
        'C13': df.Dl >= df.p_CVDDeltaPctLim,
        ACC_FLAG.get(STRATEGY, 'C10'): df.M >= df.p_CVDAcelPctLim,
        'C8': df.P >= df.p_PipSpeedLimit,
        'C11': (df.ATRsFromHma >= hmin) & (df.ATRsFromHma <= df.p_ATRsFromHmaMaxLim),
    }
    out = pd.Series(False, index=df.index)
    for rule in df.entry_rule.unique():
        m = df.entry_rule == rule
        out[m] = eval_rule(str(rule), terms)[m]
    return out


def boot(sub, col, B=2000):
    sub = sub[sub[col].notna()]
    if len(sub) < 8:
        return (np.nan, np.nan)
    key = 'date' if sub.date.nunique() >= 5 or 'symbol' not in sub else ['date', 'symbol']  # FIX-A9
    g = sub.groupby(key)[col].agg(['sum', 'count']); s, c = g['sum'].values, g['count'].values; n = len(g)
    if n < 5:
        return (np.nan, np.nan)
    o = [s[i].sum() / c[i].sum() for i in (rng.integers(0, n, n) for _ in range(B))]
    return tuple(np.percentile(o, [2.5, 97.5]))


def checks(df):
    r = df[df.cvd_ready]
    out = {
        'setups': len(df), 'complete (all forward bars)': int(df.complete.sum()),
        'share CVD missing': (~df.cvd_ready).mean(),
        'values from trigger tick': (df.values_from == 'trigger').mean(),
        'C6 == S>=CVDSpeedPctLim (CVD ready)': ((r.S >= r.p_CVDSpeedPctLim) == (r.f_C6 == 1)).mean(),
        'C13 == Dl>=CVDDeltaPctLim (CVD ready)': ((r.Dl >= r.p_CVDDeltaPctLim) == (r.f_C13 == 1)).mean(),
        f"{ACC_FLAG.get(STRATEGY, 'C10')} == max(A0,A1)>=CVDAcelPctLim (CVD ready)":
            ((r.M >= r.p_CVDAcelPctLim) == (r['f_' + ACC_FLAG.get(STRATEGY, 'C10')] == 1)).mean(),
    }
    if df.fired.notna().any():
        f = df[df.fired.notna()]
        out['fired (SignalSent)'] = int(f.fired.astype(bool).sum())
        out['entry rule rebuilt == SignalSent fired'] = (f.entry_rule_now == f.fired.astype(bool)).mean()
    return out


def rules(df):
    hmin = np.where(df.sg == 1, df.p_ATRsFromHmaMinLongLim, df.p_ATRsFromHmaMinShortLim)
    H = (df.ATRsFromHma >= hmin) & (df.ATRsFromHma <= df.p_ATRsFromHmaMaxLim)
    C8 = df.P >= df.p_PipSpeedLimit; C10 = df.M >= df.p_CVDAcelPctLim; D = df.Dl >= df.p_CVDDeltaPctLim
    rs = {
        'All setups': pd.Series(True, index=df.index),
        'All setups, CVD ready': df.cvd_ready,
        'All setups, CVD missing': ~df.cvd_ready,
        'Current rule (from params)': df.entry_rule_now,
    }
    if df.fired.notna().any():
        rs['Signals fired (SignalSent)'] = df.fired.fillna(False).astype(bool)
    if STRATEGY == TREND:  # FIX-A8
        S6 = df.S >= df.p_CVDSpeedPctLim
        rs.update({'C8 & C6 & C13 (speed only)': C8 & S6 & D, 'C8 & C9 & C13 (acel only)': C8 & C10 & D,
                   'C8 & C6 & C9 & C13 (all CVD)': C8 & S6 & C10 & D, 'CVD rule without C8': (S6 | C10) & D})
    else:
        rs['Old rule C8 C11 C10 C13'] = C8 & H & C10 & D
    rs.update({
        'Dl>=10': df.Dl >= 10, 'Dl>=20': df.Dl >= 20, 'S>=20': df.S >= 20,
        'Dl>=10 & S>=10': (df.Dl >= 10) & (df.S >= 10),
        'Dl>=10 & S>=20': (df.Dl >= 10) & (df.S >= 20),
        'Dl>=20 & S>=20': (df.Dl >= 20) & (df.S >= 20),
        'Dl>=10 +C8': D & C8, 'Dl>=10 +C11': D & H, 'Dl>=10 +C10': D & C10,
    })
    return rs


def rule_table(df, rs):
    rows = []
    for name, m in rs.items():
        for dr in ['long', 'short']:
            for sp in ['train', 'test', 'all']:
                sel = m & (df.direction == dr) & ((df.split == sp) if sp != 'all' else True)
                s = df[sel]; nd = df[(df.split == sp) if sp != 'all' else df.split.notna()].date.nunique()
                olo, ohi = boot(s, 'oracle'); slo, shi = boot(s, 'sim')
                rows.append(dict(rule=name, dir=dr, split=sp, n=len(s), per_day=len(s) / max(nd, 1),
                                 mfe=s.mfe20.mean(), mae=s.mae20.mean(), mfe_hl=s.mfe20_hl.mean(), mae_hl=s.mae20_hl.mean(),
                                 oracle=s.oracle.mean(), oracle_lo=olo, oracle_hi=ohi,
                                 stop_rate=s.stopped.mean(), sim=s.sim.mean(), sim_lo=slo, sim_hi=shi,
                                 adj10=s.adj10.mean() if 'adj10' in s else np.nan))
    return pd.DataFrame(rows)


def plateau(df):
    out = []
    for dr in ['long', 'short']:
        for sp in ['train', 'test']:
            s = df[(df.direction == dr) & (df.split == sp)]
            for d in [-1e9, 0, 10, 20, 30]:
                for a in [-1e9, 0, 10, 20, 30, 40]:
                    if d < -1e8 and a < -1e8:
                        x = s  # no CVD filter: all setups, CVD missing included
                    else:
                        x = s[(s.Dl >= d) & (s.S >= a)]  # NaN (CVD missing) never passes
                    out.append(dict(dir=dr, split=sp, Dl_min=None if d < -1e8 else d, S_min=None if a < -1e8 else a,
                                    n=len(x), oracle=x.oracle.mean(), sim=x.sim.mean()))
    return pd.DataFrame(out)


def add_costs(df, equity, slippage):
    """FIX-A10: round-trip cost of one share, in ATR."""
    px = df.entry_close
    sh = np.maximum(np.floor(equity / px / 20) * 20, 20)
    df['cost_atr'] = ((2 * np.maximum(1.0, 0.005 * sh) + 20.6e-6 * px * sh) / sh + 2 * slippage) / df.atr.where(df.atr > 0)
    df['sim_net'] = df.sim - df.cost_atr
    return df


def summary_row(s):
    lo, hi = boot(s, 'sim_net')
    return dict(n=len(s), r5=s.r5.mean() if 'r5' in s else np.nan, r10=s.r10.mean() if 'r10' in s else np.nan,
                mfe=s.mfe20.mean(), mae=s.mae20.mean(), stop_rate=s.stopped.mean(), sim=s.sim.mean(),
                cost_atr=s.cost_atr.mean(), sim_net=s.sim_net.mean(), sim_net_lo=lo, sim_net_hi=hi)


def by_interval(df, rs):
    rows = []
    for name, m in rs.items():
        for iv in sorted(df.interval.unique()):
            for dr in ['long', 'short', 'both']:
                s = df[m & (df.interval == iv) & ((df.direction == dr) if dr != 'both' else True)]
                rows.append(dict(rule=name, interval=iv, dir=dr, **summary_row(s)))
    return pd.DataFrame(rows)


def cvd_grid(df):
    """FIX-A11. The non-CVD part of the entry rule is kept as it is. join = how speed and acceleration are combined."""
    rule = str(df.entry_rule.iloc[-1])
    base = (df.P >= df.p_PipSpeedLimit) if 'C8' in rule else pd.Series(True, index=df.index)
    base &= df.cvd_ready.astype(bool)
    joins = ['S or A', 'S and A'] if STRATEGY == TREND else ['S', 'S and A']
    rows = []
    for iv in ['all'] + sorted(df.interval.unique()):
        d0 = df[base & ((df.interval == iv) if iv != 'all' else True)]
        for d in [0, 10, 20, 30, 40]:
            for s_ in [0, 10, 20, 30, 40, 50]:
                for j in joins:
                    for a in ([20, 30, 40, 50, 60, 80] if j != 'S' else [None]):
                        sp, ac = d0.S >= s_, (d0.M >= a) if a is not None else True
                        x = d0[(d0.Dl >= d) & ((sp | ac) if j == 'S or A' else (sp & ac))]
                        row = dict(interval=iv, join=j, Dl_min=d, S_min=s_, A_min=a)
                        for sp_ in ['train', 'test']:
                            y = x[x.split == sp_]
                            row.update({f'n_{sp_}': len(y), f'sim_{sp_}': y.sim.mean(), f'sim_net_{sp_}': y.sim_net.mean()})
                        rows.append(row)
    return pd.DataFrame(rows)


def trades_scored(t, df):
    """Each trade with the values on its trigger tick (the merged file holds the last tick of the bar)."""
    iv = 'ind_Interval' if 'ind_Interval' in t else 'Interval'
    if iv not in t or 'SignalBar' not in t:
        return None
    x = t.drop(columns=['symbol', 'date'], errors='ignore').copy(); x['k_date'] = pd.to_datetime(x.EntryDate).dt.strftime('%Y%m%d')
    x['k_iv'] = pd.to_numeric(x[iv]); x['k_bar'] = pd.to_numeric(x.SignalBar)
    keep = ['symbol', 'date', 'interval', 'bar', 'time', 'direction', 'entry_close', 'atr', 'S', 'A0', 'A1', 'M', 'Dl', 'P',
            'ATRsFromHma', 'cost_atr', 'sim', 'sim_net', 'mfe20', 'mae20']
    return x.merge(df[keep], left_on=['Symbol', 'k_date', 'k_iv', 'k_bar'],
                   right_on=['symbol', 'date', 'interval', 'bar'], how='left').drop(columns=['k_date', 'k_iv', 'k_bar', 'symbol'])


def trades_summary(path, legs_path=None):
    t = pd.concat([pd.read_csv(p, low_memory=False) for p in path], ignore_index=True)  # one file or several
    t = t[t.Symbol.notna()].copy()
    t['symbol'] = t.Symbol
    if 'InitStop' in t and t.InitStop.fillna(0).gt(0).any():
        risk = (t.EntryPrice - t.InitStop).abs() * t.Shares
        t['R'] = np.where(risk > 0, t['Profit/Loss'] / risk, np.nan); t['R_basis'] = 'InitStop'
    elif 'ind_AvgATR' in t:
        t['R'] = t['Profit/Loss'] / (t.Shares * t.ind_AvgATR); t['R_basis'] = 'AvgATR'
    else:
        t['R'] = np.nan; t['R_basis'] = 'none (no InitStop or ind_AvgATR column)'
    t['date'] = t.EntryDate
    t['side'] = np.where(t.EntryName.str.startswith('L'), 'long', 'short')
    rows = []
    for side in ['long', 'short', 'all']:
        s = t if side == 'all' else t[t.side == side]
        if len(s) == 0:
            continue
        lo, hi = boot(s, 'R')
        rows.append(dict(side=side, n=len(s), net=s['Profit/Loss'].sum(), avg=s['Profit/Loss'].mean(),
                         win=(s['Profit/Loss'] > 0).mean(), avgR=s.R.mean(), R_lo=lo, R_hi=hi, R_basis=t.R_basis.iloc[0]))
        if 'NetPL' in s:  # FIX-A10: after broker costs
            rows[-1].update(costs=s.TotalCost.sum(), net_after_costs=s.NetPL.sum())
    if legs_path:
        lg = pd.concat([pd.read_csv(p) for p in legs_path], ignore_index=True)
        ex = lg.groupby(['Side', 'ExitName'])['Profit'].agg(['count', 'sum', 'mean']).reset_index()
    else:
        ex = t.groupby(['side', 'ExitName'])['Profit/Loss'].agg(['count', 'sum', 'mean']).reset_index()
    return pd.DataFrame(rows), ex, t


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('signals', nargs='*', help='signals JSON file(s); hold only signals that fired (use --logs for all setups)')
    ap.add_argument('--logs', help='indicator log folder (C:\\Invest\\logs\\ind)')
    ap.add_argument('--extra-dir', nargs='+', help='more log folders: a path, or a folder inside or next to --logs (e.g. 1222)')
    ap.add_argument('-r', '--recursive', action='store_true')
    ap.add_argument('--strategy', choices=list(LIMITS), required=True)
    ap.add_argument('--split', default=None, help='YYYYMMDD; train < split <= test (default: median date)')
    ap.add_argument('--trades', nargs='+'); ap.add_argument('--legs', nargs='+'); ap.add_argument('--out', default='out')
    ap.add_argument('--horizon', type=int, default=20)
    ap.add_argument('--sim-target', type=float, default=2.0); ap.add_argument('--sim-stop', type=float, default=1.5)
    ap.add_argument('--equity', type=float, default=20000, help='position size used for the cost estimate')
    ap.add_argument('--slippage', type=float, default=0.01, help='assumed slippage per share and side')
    a = ap.parse_args(); STRATEGY = a.strategy
    if bool(a.logs) == bool(a.signals):
        ap.error('give either --logs DIR or a signals JSON')
    os.makedirs(a.out, exist_ok=True); prefix = os.path.join(a.out, a.strategy)

    if a.logs:
        raw, notes = setups_from_logs(a.logs, a.strategy, a.recursive, a.horizon, a.extra_dir)
    else:
        raw, notes = setups_from_json(a.signals, a.strategy, a.horizon)
        print('JSON input: new files hold only signals that FIRED, so tighter limits can be tested but not looser ones;\n'
              '            use --logs for all setups. Old files: SignalSent was not logged, CVD exactly 0 = missing.')
    df = score(raw, a.horizon, a.sim_target, a.sim_stop)
    n_all = len(df); df = df[df.complete].copy()
    df['entry_rule_now'] = entry_rule_mask(df)
    if df.empty:
        raise SystemExit('No setups with all forward bars.')
    df = add_costs(df, a.equity, a.slippage)
    split = a.split or sorted(df.date.unique())[len(df.date.unique()) // 2]
    df['split'] = np.where(df.date < str(split), 'train', 'test')
    print(f'{n_all} setups read, {len(df)} with all {a.horizon} forward bars, {df.date.nunique()} days, '
          f'{df.date.min()}..{df.date.max()}, split at {split}')
    print('Source:', notes)
    if notes.get('files_no_params'):
        print(f"  WARNING: {notes['files_no_params']} log file(s) had no params file; fallback LIMITS used for them.")
    if notes.get('files_old_format'):
        print(f"  WARNING: {notes['files_old_format']} log file(s) are in the old format "
              '(SignalSent not logged; CVD exactly 0 treated as missing).')
    print('Checks:'); [print(f'  {k}: {v:.3f}' if isinstance(v, float) else f'  {k}: {v}') for k, v in checks(df).items()]
    pd.set_option('display.width', 250); pd.set_option('display.max_rows', 500)
    rt = rule_table(df, rules(df)); rt.to_csv(f'{prefix}-rules.csv', index=False)
    print(rt[rt.split != 'all'].round(2).to_string(index=False))
    plateau(df).to_csv(f'{prefix}-plateau.csv', index=False)
    bi = by_interval(df, rules(df)); bi.to_csv(f'{prefix}-by_interval.csv', index=False)
    print('\nBy interval (sim_net = after estimated costs, in ATR)')
    print(bi[(bi.dir == 'both') & (bi.n > 0)].round(2).to_string(index=False))
    cvd_grid(df).to_csv(f'{prefix}-cvd_grid.csv', index=False)
    drop = [c for c in df.columns if (c.startswith('r') and c[1:].isdigit()) or c.startswith('fwd_')]
    df.drop(columns=drop).to_csv(f'{prefix}-signals_scored.csv', index=False)
    if a.trades:
        summ, ex, t = trades_summary(a.trades, a.legs)
        print(summ.round(2).to_string(index=False)); print(ex.round(2).to_string(index=False))
        summ.to_csv(f'{prefix}-trades_summary.csv', index=False)
        ts = trades_scored(t, df)
        if ts is not None:
            ts.to_csv(f'{prefix}-trades_scored.csv', index=False)
            print(f'Trades matched to a signal: {ts.atr.notna().sum()} of {len(ts)}')
    print('Wrote', a.out)
