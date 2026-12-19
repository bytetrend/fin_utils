"""
Reversal strategy signal analysis (AtsFastReversal / AtsSlowReversal).

Usage:
  python analyze_reversal_signals.py SIGNALS.json --strategy AtsFastReversal   [--split 20261015] [--out DIR]
  python analyze_reversal_signals.py SIGNALS.json --strategy AtsSlowReversal
  optional: --trades MERGED.csv   (adds trade summary + day-clustered CI)

Conventions (same as the earlier chat):
  sg = +1 long / -1 short. Aligned values: S=CVDSpeedPct*sg, A0=CVDAcelPct*sg, A1=CVDAcelPct_1*sg,
  M=max(A0,A1), Dl=CVDDeltaPct*sg, P=PipSpeed*sg.
  r_k = fwd_ret_atr[k] (already direction-aligned, in AvgATR units).
  mfe20/mae20 = best/worst close over 20 bars.
  oracle = best close reached before the close hits -1.5 ATR (initial stop) -> the "exit at max profit" ceiling.
  sim = fixed exit on closes: +2 ATR target, -1.5 ATR stop, else bar-20 close.
  adj10 = r10 minus that day's market drift (mean raw move of all signals that day, re-aligned).
  CIs = 95% bootstrap clustered by day.
If the JSON gains fwd_high / fwd_low per bar, swap them into mfe/mae/oracle (see TODO).
"""
import argparse, json, os
import numpy as np, pandas as pd
from optimizer_constants import STRATEGIES

LIMITS = {  # used only to rebuild the "current rule" for comparison
    'AtsFastReversal': dict(pip=0.6, hmin_long=0.6, hmin_short=0.8, hmax=1.5, accel=30, delta=10),
    'AtsSlowReversal': dict(pip=0.5, hmin_long=0.6, hmin_short=0.7, hmax=1.5, accel=30, delta=10),
}
rng = np.random.default_rng(0)


def load(path):
    sig = json.load(open(path))['signals']
    rows = []
    for s in sig:
        if not s.get('complete', True):
            continue
        # v2: only real setups. Rows whose 'signal' is not exactly +/-1 are other map entries
        # (values like +/-5..180); the JSON builder also scaled their fwd_ret_atr by that value.
        if abs(s.get('signal', 1)) != 1:
            continue
        if not all(s['flags'].get(c, 1) == 1 for c in ('C1', 'C2', 'C4')):
            continue
        r = {k: s[k] for k in ['id', 'symbol', 'date', 'time', 'bar', 'direction', 'interval', 'entry_close', 'atr']}
        r.update(s['indicators']); r.update({'f_' + k: v for k, v in s['flags'].items()})
        dsg = 1 if s['direction'] == 'long' else -1  # v2: rebuild from closes, never trust the stored scaling
        f = [dsg * (c - s['entry_close']) / s['atr'] for c in s['fwd_close']]
        f = f + [np.nan] * (20 - len(f))
        for k in range(20):
            r[f'r{k+1}'] = f[k]
        # TODO: if s has fwd_high/fwd_low, compute aligned high/low returns here
        rows.append(r)
    df = pd.DataFrame(rows).drop_duplicates(['symbol', 'date', 'bar', 'interval', 'direction'])
    sg = np.where(df.direction == 'long', 1, -1); df['sg'] = sg
    df['S'] = df.CVDSpeedPct * sg; df['A0'] = df.CVDAcelPct * sg; df['A1'] = df.CVDAcelPct_1 * sg
    df['M'] = np.maximum(df.A0, df.A1); df['Dl'] = df.CVDDeltaPct * sg; df['P'] = df.PipSpeed * sg
    R = df[[f'r{k}' for k in range(1, 21)]].values
    df['mfe20'] = np.nanmax(R, 1); df['mae20'] = np.nanmin(R, 1)
    orc, sim, stopped = [], [], []
    for row in R:
        hit = np.where(row <= -1.5)[0]; j = hit[0] if len(hit) else len(row) - 1
        orc.append(np.nanmax(row[:j + 1])); stopped.append(len(hit) > 0)
        out = row[-1]
        for x in row:
            if x >= 2: out = 2.0; break
            if x <= -1.5: out = -1.5; break
        sim.append(out)
    df['oracle'] = orc; df['sim'] = sim; df['stopped'] = stopped
    for k in (10, 20):
        raw = df[f'r{k}'] * sg
        df[f'adj{k}'] = df[f'r{k}'] - sg * raw.groupby(df.date).transform('mean')
    return df


def boot(sub, col, B=2000):
    if len(sub) < 8:
        return (np.nan, np.nan)
    g = sub.groupby('date')[col].agg(['sum', 'count']); s, c = g['sum'].values, g['count'].values; n = len(g)
    o = [s[i].sum() / c[i].sum() for i in (rng.integers(0, n, n) for _ in range(B))]
    return tuple(np.percentile(o, [2.5, 97.5]))


def check_flags(df, L):
    """Confirms how the logged flags are computed (C10 uses previous bar; C13 sign)."""
    sg = df.sg
    out = {f'C6 == S>={x}': ((df.S >= x) == (df.f_C6 == 1)).mean() for x in (10, 20, 30, 40)}
    for d in ('long', 'short'):
        m = df.direction == d
        out[f'C13 aligned ({d})'] = ((df.Dl[m] >= L['delta']) == (df.f_C13[m] == 1)).mean()
        out[f'C13 raw>=lim ({d})'] = ((df.CVDDeltaPct[m] >= L['delta']) == (df.f_C13[m] == 1)).mean()
    out['share CVD logged as exactly 0'] = ((df.CVDSpeedPct == 0) & (df.CVDDeltaPct == 0)).mean()
    out['  ...restricted to nonzero rows: C6 == S>=40'] = ((df.S >= 40) == (df.f_C6 == 1))[(df.CVDSpeedPct != 0)].mean()
    return out | {
        'C10 == max(A0,A1)>=accel': ((df.M >= L['accel']) == (df.f_C10 == 1)).mean(),
        'C13 == raw Delta>=lim (NOT aligned)': ((df.CVDDeltaPct >= L['delta']) == (df.f_C13 == 1)).mean(),
        'C13 == aligned Delta>=lim (fixed)': ((df.Dl >= L['delta']) == (df.f_C13 == 1)).mean(),
    }


def rules(df, L):
    H = (df.ATRsFromHma >= np.where(df.sg == 1, L['hmin_long'], L['hmin_short'])) & (df.ATRsFromHma <= L['hmax'])
    C8 = df.PipSpeed.abs() >= L['pip']; C10 = df.M >= L['accel']; D = df.Dl >= L['delta']
    return {
        'All setups': df.S > -1e9,
        'Current rule C8 C11 C10 C13(fixed)': C8 & H & C10 & D,
        'Dl>=10': df.Dl >= 10, 'Dl>=20': df.Dl >= 20, 'S>=20': df.S >= 20,
        'Dl>=10 & S>=10': (df.Dl >= 10) & (df.S >= 10),
        'Dl>=10 & S>=20': (df.Dl >= 10) & (df.S >= 20),
        'Dl>=20 & S>=20': (df.Dl >= 20) & (df.S >= 20),
        'Dl>=10 +C8': D & C8, 'Dl>=10 +C11': D & H, 'Dl>=10 +C10': D & C10,
    }


def rule_table(df, rs):
    rows = []
    for name, m in rs.items():
        for dr in ['long', 'short']:
            for sp in ['train', 'test', 'all']:
                sel = m & (df.direction == dr) & ((df.split == sp) if sp != 'all' else True)
                s = df[sel]; nd = df[(df.split == sp) if sp != 'all' else df.split.notna()].date.nunique()
                olo, ohi = boot(s, 'oracle'); slo, shi = boot(s, 'sim')
                rows.append(dict(rule=name, dir=dr, split=sp, n=len(s), per_day=len(s) / max(nd, 1),
                                 mfe=s.mfe20.mean(), mae=s.mae20.mean(), oracle=s.oracle.mean(), oracle_lo=olo, oracle_hi=ohi,
                                 stop_rate=s.stopped.mean(), sim=s.sim.mean(), sim_lo=slo, sim_hi=shi, adj10=s.adj10.mean()))
    return pd.DataFrame(rows)


def plateau(df):
    out = []
    for dr in ['long', 'short']:
        for sp in ['train', 'test']:
            s = df[(df.direction == dr) & (df.split == sp)]
            for d in [-1e9, 0, 10, 20, 30]:
                for a in [-1e9, 0, 10, 20, 30, 40]:
                    x = s[(s.Dl >= d) & (s.S >= a)]
                    out.append(dict(dir=dr, split=sp, Dl_min=None if d < -1e8 else d, S_min=None if a < -1e8 else a,
                                    n=len(x), oracle=x.oracle.mean(), sim=x.sim.mean()))
    return pd.DataFrame(out)


def trades_summary(path):
    t = pd.read_csv(path)
    t = t[t.Symbol.notna()]
    t['R'] = t['Profit/Loss'] / (t.Shares * t.ind_AvgATR)
    t['day'] = t.EntryDate
    t['side'] = np.where(t.EntryName.str.startswith('L'), 'long', 'short')
    rows = []
    for side in ['long', 'short', 'all']:
        s = t if side == 'all' else t[t.side == side]
        if len(s) == 0:
            continue
        lo, hi = boot(s.rename(columns={'day': 'date'}), 'R')
        rows.append(dict(side=side, n=len(s), net=s['Profit/Loss'].sum(), avg=s['Profit/Loss'].mean(),
                         win=(s['Profit/Loss'] > 0).mean(), avgR=s.R.mean(), R_lo=lo, R_hi=hi))
    ex = t.groupby(['side', 'ExitName'])['Profit/Loss'].agg(['count', 'sum', 'mean']).reset_index()
    return pd.DataFrame(rows), ex, t


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    supported_strategies = [strategy for strategy in STRATEGIES if strategy in LIMITS]
    ap.add_argument('signals'); ap.add_argument('--strategy', choices=supported_strategies, required=True)
    ap.add_argument('--split', default=None, help='YYYYMMDD; train < split <= test (default: median date)')
    ap.add_argument('--trades'); ap.add_argument('--out', default='out')
    a = ap.parse_args(); os.makedirs(a.out, exist_ok=True); L = LIMITS[a.strategy]
    output_prefix = os.path.join(a.out, a.strategy)
    df = load(a.signals)
    split = a.split or sorted(df.date.unique())[len(df.date.unique()) // 2]
    df['split'] = np.where(df.date < split, 'train', 'test')
    print(f'{len(df)} signals, {df.date.nunique()} days, {df.date.min()}..{df.date.max()}, split at {split}')
    print('Flag checks:'); [print(f'  {k}: {v:.3f}') for k, v in check_flags(df, L).items()]
    pd.set_option('display.width', 250); pd.set_option('display.max_rows', 500)
    rt = rule_table(df, rules(df, L)); rt.to_csv(f'{output_prefix}-rules.csv', index=False)
    print(rt[rt.split != 'all'].round(2).to_string(index=False))
    plateau(df).to_csv(f'{output_prefix}-plateau.csv', index=False)
    df.drop(columns=[c for c in df.columns if c.startswith('r') and c[1:].isdigit()]).to_csv(
        f'{output_prefix}-signals_scored.csv', index=False)
    if a.trades:
        summ, ex, t = trades_summary(a.trades)
        print(summ.round(2).to_string(index=False)); print(ex.round(2).to_string(index=False))
        summ.to_csv(f'{output_prefix}-trades_summary.csv', index=False)
    print('Wrote', a.out)
