from collections import Counter
import numpy as np
import pandas as pd

FEES = ['brokerage','stt','exchange_txn','ipft','sebi','stamp_duty','gst','total_charges']


def metrics(df,dates,c,skips=(),launched=None,symbol_days=None):
    dates = set(dates)
    if not df.empty:
        dates.update(df.exit_ts_ist.dt.date)
    dates = sorted(dates)
    if launched is None:
        launched = df.config_id.nunique() if len(df) else 0
    counts = Counter(s.reason for s in skips if s.severity=='skip')
    out = dict(universe_days=len(dates),launched_variants=launched,trades=len(df),skipped=sum(counts.values()),top_skip=counts.most_common(1)[0][0] if counts else '')
    if df.empty:
        return out | dict(exposure_pct=0.,net_pnl_inr=0., max_drawdown_inr=0., max_drawdown_pct=0., sharpe=np.nan)
    df = df.sort_values('exit_ts_ist')
    net = df.net_pnl_inr
    win,loss = net[net>0],net[net<0]
    # Splits are assigned by entry. Retain exits beyond the split boundary.
    daily = net.groupby(df.exit_ts_ist.dt.date).sum().reindex(dates,fill_value=0.)
    # Untraded launched variants hold cash.
    daily /= launched
    equity = c['capital']+daily.cumsum()
    peak = equity.cummax().clip(lower=c['capital'])
    losses = net.lt(0)
    # Union of trading-minute intervals, per instrument and variant.
    exposure = 0
    for _,group in df.groupby(['config_id','symbol']):
        last = None
        for r in group.sort_values('entry_ts_ist').itertuples():
            if last is None or r.entry_ts_ist>=last:
                exposure += r.minutes_held
            elif r.exit_ts_ist>last:
                exposure += min(r.minutes_held,(r.exit_ts_ist-last).total_seconds()/60)
            last = max(last,r.exit_ts_ist) if last else r.exit_ts_ist
    if symbol_days is None:
        capacity = df.symbol.nunique()*len(dates)*375*launched
    else:
        exits = {s:set(group.exit_ts_ist.dt.date) for s,group in df.groupby('symbol')}
        capacity = 375*launched*sum(len(days | exits.get(s,set())) for s,days in symbol_days.items())
    totals = {col:df[col].sum() for col in ['gross_pnl_pts','gross_pnl_inr','net_pnl_pts',
              'net_pnl_inr','single_lot_inr',*[k+'_inr' for k in FEES]]}
    return out | totals | dict(win_pct=100*(net>0).mean(),avg_win=win.mean(),avg_loss=loss.mean(),
        payoff=-win.mean()/loss.mean(),profit_factor=-win.sum()/loss.sum() if len(loss) else np.nan,
        max_drawdown_inr=(peak-equity).max(),max_drawdown_pct=(100*(peak-equity)/peak).max(),
        sharpe=np.sqrt(c['annual_days'])*daily.mean()/daily.std() if daily.std()>0 else np.nan,
        worst_day=daily.min(),max_consecutive_losses=losses.groupby((~losses).cumsum()).sum().max(),
        avg_bars=df.bars_held.mean(),avg_minutes=df.minutes_held.mean(),exposure_pct=100*exposure/capacity,
        avg_net_pct=df.net_pct.mean(),sl_hit_pct=100*df.exit_reason.str.endswith('sl').mean())


def plateau(scores,axes):
    scores = scores.copy()
    scores['flag'] = 'INSUFFICIENT NEIGHBORS'
    scores['neighbor_median'] = np.nan
    if 'sharpe' not in scores:
        return scores
    fields = ['timeframe',*axes]
    lookup = {tuple(row[f] for f in fields):row.sharpe for _,row in scores.iterrows()}
    for i,row in scores.iterrows():
        neighbors = []
        for field,values in axes.items():
            pos = values.index(row[field])
            for j in [pos-1,pos+1]:
                if 0<=j<len(values):
                    key = tuple(values[j] if f==field else row[f] for f in fields)
                    value = lookup.get(key,np.nan)
                    if pd.notna(value):
                        neighbors.append(value)
        if len(neighbors)>=2 and pd.notna(row.sharpe):
            med = np.median(neighbors)
            scores.at[i,'neighbor_median'] = med
            if med <= 0 or row.sharpe <= 0:
                scores.at[i,'flag'] = 'UNPROFITABLE'
            else:
                scores.at[i,'flag'] = 'FRAGILE SPIKE' if row.sharpe>2*med else 'PLATEAU'
    return scores.sort_values(['neighbor_median','sharpe'],ascending=False)
