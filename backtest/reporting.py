from collections import Counter
from dataclasses import asdict
from .options_engine import regime
import pandas as pd
from .metrics import metrics,plateau
from .strategies.base import SkipRecord


def table(df):
    def line(values):
        return '| '+' | '.join(str(v).replace('|','/').replace('\n',' ') for v in values)+' |'
    return '\n'.join([line(df.columns),line(['---']*len(df.columns)),
                      *(line(row) for row in df.itertuples(index=False,name=None))])


def report(path,name,df,skips,configs,axes,dates,c,coverage=None,launched=None):
    folder = path/name
    folder.mkdir(exist_ok=True)
    if df.empty:
        df = pd.DataFrame(columns=LEDGER)
    df.to_csv(folder/'trades.csv',index=False)
    df.to_parquet(folder/'trades.parquet',index=False,compression='zstd')
    events = pd.DataFrame([asdict(s) for s in skips],columns=SkipRecord.__annotations__.keys())
    events.to_csv(folder/'skipped_trades.csv',index=False)
    options = df[df.stage=='options'] if len(df) else df
    primary = 'spot' if c['mode']=='stage0' else 'options'
    main = options if primary=='options' or not len(df) else df[df.stage=='spot']
    def measure(rows,stage,col=None,value=None,events=()):
        source = 'spot' if stage=='spot' else 'options'
        by_symbol = coverage[source] if coverage is not None else {
            s:set(dates) for s in df.symbol.unique()}
        keys = set(launched[stage] if launched is not None else configs)
        if col == 'symbol':
            by_symbol = {value:by_symbol[value]}
        elif col == 'expiry_regime':
            by_symbol = {s:{d for d in ds if regime(d)==value} for s,ds in by_symbol.items()}
        elif col == 'is_oos':
            by_symbol = {s:{d for d in ds if (str(d)>c['split'])==value} for s,ds in by_symbol.items()}
        elif col == 'config_id':
            keys = {value}
        elif col == 'timeframe':
            keys = {k for k in keys if configs[k]['timeframe']==value}
        elif col == 'dte_at_entry':
            keys = {k for k in keys if configs[k].get('days',value)==value
                    and configs[k].get('min_dte',0)<=value<=configs[k].get('max_dte',9999)}
        universe = set().union(*by_symbol.values())
        return metrics(rows,universe,c,events,len(keys),by_symbol)

    scores = []
    grouped = dict(tuple(main.groupby('config_id')))
    by_config = {}
    for skip in skips:
        by_config.setdefault(skip.config_id,[]).append(skip)
    for key,params in configs.items():
        rows = grouped.get(key,main.iloc[:0])
        scores.append(dict(config_id=key,stage=primary,**params) |
                      measure(rows,primary,'config_id',key,by_config.get(key,[])))
    ranked = plateau(pd.DataFrame(scores),axes)
    ranked.to_csv(folder/'metrics_by_config.csv',index=False)
    splits = []
    if len(df):
        for stage,frame in df.groupby('stage'):
            for col in ['direction','timeframe','alert_streak_len','expiry_regime','is_oos',
                        'dte_at_entry','symbol','config_id']:
                for value,g in frame.groupby(col):
                    splits.append(dict(stage=stage,split=col,value=value)|measure(g,stage,col,value))
    pd.DataFrame(splits if splits else {'stage':[],'split':[],'value':[]}).to_csv(folder/'splits.csv',index=False)
    row = measure(main,primary,events=skips)
    summary = [name,primary,len(main),round(row.get('net_pnl_pts',0),2),
               round(row.get('net_pnl_inr',0),2),round(row.get('win_pct',0),1),row['skipped'],
               sum(s.severity=='warning' for s in skips)]
    return summary,events,ranked


def finish(path,rows,events,frames,ranks,c,health=()):
    info = pd.DataFrame(rows,columns=['Strategy','Stage','Legs','Net points','Net INR','Win %','Skipped','Warnings'])
    logs = pd.concat(events,ignore_index=True)
    gaps = pd.DataFrame(health,columns=['symbol','date','reason','present_minutes','missing_minutes',
                                        'first_missing_ts','last_missing_ts']).drop_duplicates(['symbol','date'])
    gaps.to_csv(path/'spot_minute_gaps.csv',index=False)
    logs.to_csv(path/'skipped_trades.csv',index=False)
    counts = logs.groupby(['strategy','severity','reason']).size().reset_index(name='count')
    symbols = logs.groupby('symbol').size().rename('events').reset_index()
    worst = gaps.sort_values('missing_minutes',ascending=False).head(20)
    warning = ''
    if 'MISSING_EARNINGS_CALENDAR' in logs.reason.values:
        warning = '**WARNING — Earnings calendar unavailable. Stock trades have no earnings blackout.**'
    if 'VARIANT_ERROR' in logs.reason.values:
        warning += '\n**WARNING — A variant failed. Inspect skipped_trades.csv.**'
    (path/'missing_data_report.md').write_text('\n'.join(['# Missing data and exclusions',warning,
        'Full records in skipped_trades.csv and spot_minute_gaps.csv.',
        '## Events by reason',table(logs.reason.value_counts().head(100).rename_axis('reason').reset_index()),
        '## By strategy',table(counts.head(100)),'## By symbol',table(symbols.nlargest(100,'events')),
        f'## Worst 20 of {len(gaps)} incomplete symbol sessions',table(worst)]))
    lines = ['# Offline backtest',c['description'],warning,'',table(info),'',
             'Daily curves divide realized P&L by launched_variants including inactive cash. universe_days counts covered sessions for eligible symbols (spot intersected with option dates for options), restricted by symbol, calendar regime or entry split where applicable, plus all actual exit dates. Other splits retain flat sessions. Exposure uses covered symbol-days.',
             'Totals pool overlapping variants and count each option leg separately. They are not portfolio returns.',
             f"Out of sample starts after {c['split']}. See splits.csv for direction, regime and timeframe.",
             'entry_regime uses entry date. expiry_regime uses contract expiry (entry date for spot).',
             'Spot R uses directional raw spot movement. Option R uses gross premium points after slippage divided by initial risk (explicit hard stop or delta estimate).',
             'BANKNIFTY weekly contracts ended in November 2024. Tuesday regime begins September 2025.',
             'Missing exits are excluded. Check missing_data_report.md before comparing strategies.',
             'Stock lots without a verified size use one unit.']
    df = frames.get('ema5_bb')
    if df is not None and len(df):
        lines += ['','## EMA5 and Bollinger bands']
        def compare(label,g):
            if g.empty:
                lines.append(f'- {label} — insufficient data.')
                return None
            mean = g.net_pct.mean()
            lines.append(f'- {label} — {len(g)} legs, mean net {mean:.3f}% per leg.')
            return mean
        spot = compare('Stage 0 spot',df[df.stage=='spot'])
        if spot is not None:
            lines.append('Spot expectancy was '+('positive.' if spot>0 else 'zero or negative.'))
        opt = df[df.stage=='options']
        edge = compare('Short options',opt)
        bench = df[df.stage=='random']
        unmatched = logs.loc[logs.reason=='NO_RANDOM_MATCH','detail']
        failures = Counter()
        for detail in unmatched:
            for pair in detail.split(', '):
                if '=' in pair:
                    reason,n = pair.split('=')
                    failures[reason] += int(n)
        attempts = len(bench)+len(unmatched)
        if attempts:
            lines.append(f'Random match rate {len(bench)}/{attempts} ({100*len(bench)/attempts:.1f}%).')
            lines.append('Failed candidates in unmatched controls — '+str(dict(failures)))
        baseline = frames.get('short_strangle',pd.DataFrame())
        for label,g in [('Random matched entries',bench),('Short strangle baseline',baseline)]:
            other = compare(label,g)
            base = edge
            if label.startswith('Random') and len(g):
                base = compare('Matched EMA subset',opt[opt.trade_id.isin(g.matched_id)])
            if other is not None and base is not None:
                lines.append('EMA '+('beat ' if base>other else 'did not beat ')+label.lower()+' on mean net percentage.')
        for col in ['direction','expiry_regime','is_oos']:
            for k,g in opt.groupby(col):
                compare(f'{col} = {k}',g)
        for expiry,group in opt.groupby(opt.dte_at_entry.eq(0)):
            compare('Expiry day' if expiry else 'Before expiry day',group)
    if ranks is not None:
        robust = ranks[(ranks.flag=='PLATEAU') & (ranks.neighbor_median>0) & (ranks.sharpe>0)]
        lines.append('Highest neighbor median — '+str(robust.iloc[0].config_id)
                     if len(robust) else 'No profitable plateau found')
    (path/'summary.md').write_text('\n'.join(lines)+'\n')

LEDGER = """trade_id strategy config_id symbol direction stage expiry_date dte_at_entry timeframe
alert_streak_len alert_bar_start_ist alert_bar_close_ist alert_high alert_low alert_ema5
alert_bb_upper alert_bb_lower bb_length bb_std trigger_bar_ts_ist entry_ts_ist entry_spot
entry_contract_symbol entry_strike entry_option_type entry_delta entry_iv entry_option_price_raw
entry_slippage entry_fill_price exit_ts_ist exit_spot exit_option_price_raw exit_slippage
exit_fill_price exit_reason lot_size num_lots gross_pnl_pts gross_pnl_inr net_pnl_inr net_pnl_pts
net_pct single_lot_inr breakeven stop_mode initial_spot_stop spot_r_multiple option_r_multiple option_risk_basis entry_regime bars_held minutes_held cost_regime expiry_regime
data_warnings hourly_premiums clearance_mode strike_mode trail_at hard_sl_multiple exit_mode brokerage_inr
exchange_txn_inr ipft_inr sebi_inr stt_inr stamp_duty_inr gst_inr total_charges_inr is_oos""".split()
