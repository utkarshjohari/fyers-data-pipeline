from dataclasses import asdict
import pandas as pd
from .metrics import metrics,plateau
from .strategies.base import SkipRecord


def table(df):
    def line(values):
        return '| '+' | '.join(str(v).replace('|','/').replace('\n',' ') for v in values)+' |'
    return '\n'.join([line(df.columns),line(['---']*len(df.columns)),
                      *(line(row) for row in df.itertuples(index=False,name=None))])


def report(path,name,df,skips,configs,axes,dates,c):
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
    scores = []
    grouped = dict(tuple(main.groupby('config_id')))
    by_config = {}
    for skip in skips:
        by_config.setdefault(skip.config_id,[]).append(skip)
    for key,params in configs.items():
        rows = grouped.get(key,main.iloc[:0])
        scores.append(dict(config_id=key,stage=primary,**params) |
                      metrics(rows,dates,c,by_config.get(key,[])))
    ranked = plateau(pd.DataFrame(scores),axes)
    ranked.to_csv(folder/'metrics_by_config.csv',index=False)
    splits = []
    if len(df):
        for stage,frame in df.groupby('stage'):
            for col in ['direction','timeframe','alert_streak_len','expiry_regime','is_oos',
                        'dte_at_entry','symbol','config_id']:
                for value,g in frame.groupby(col):
                    universe = dates
                    if col=='is_oos':
                        universe = [d for d in dates if (str(d)>c['split'])==value]
                    splits.append(dict(stage=stage,split=col,value=value)|metrics(g,universe,c))
    pd.DataFrame(splits if splits else {'stage':[],'split':[],'value':[]}).to_csv(folder/'splits.csv',index=False)
    row = metrics(main,dates,c,skips)
    summary = [name,primary,len(main),round(row.get('net_pnl_pts',0),2),
               round(row.get('net_pnl_inr',0),2),round(row.get('win_pct',0),1),row['skipped'],
               sum(s.severity=='warning' for s in skips)]
    return summary,events,ranked


def finish(path,rows,events,frames,ranks,c):
    info = pd.DataFrame(rows,columns=['Strategy','Stage','Legs','Net points','Net INR','Win %','Skipped','Warnings'])
    logs = pd.concat(events,ignore_index=True)
    counts = logs.groupby(['strategy','severity','reason']).size().reset_index(name='count')
    warning = ''
    if 'MISSING_EARNINGS_CALENDAR' in logs.reason.values:
        warning = '**WARNING — Earnings calendar unavailable. Stock trades have no earnings blackout.**'
    if 'VARIANT_ERROR' in logs.reason.values:
        warning += '\n**WARNING — A variant failed. Inspect skipped_trades.csv.**'
    (path/'missing_data_report.md').write_text('\n'.join(['# Missing data and exclusions',warning,
        table(counts),'','## Every event',table(logs)]))
    lines = ['# Offline backtest',c['description'],warning,'',table(info),'',
             'Totals pool overlapping variants and count each option leg separately. They are not portfolio returns.',
             f"Out of sample starts after {c['split']}. See splits.csv for direction, regime and timeframe.",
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
        robust = ranks[ranks.flag=='PLATEAU']
        lines.append('Highest neighbor median — '+(str(robust.iloc[0].config_id) if len(robust) else 'insufficient evidence'))
    (path/'summary.md').write_text('\n'.join(lines)+'\n')

LEDGER = """trade_id strategy config_id symbol direction stage expiry_date dte_at_entry timeframe
alert_streak_len alert_bar_start_ist alert_bar_close_ist alert_high alert_low alert_ema5
alert_bb_upper alert_bb_lower bb_length bb_std trigger_bar_ts_ist entry_ts_ist entry_spot
entry_contract_symbol entry_strike entry_option_type entry_delta entry_iv entry_option_price_raw
entry_slippage entry_fill_price exit_ts_ist exit_spot exit_option_price_raw exit_slippage
exit_fill_price exit_reason lot_size num_lots gross_pnl_pts gross_pnl_inr net_pnl_inr net_pnl_pts
net_pct single_lot_inr r_multiple_realized bars_held minutes_held cost_regime expiry_regime
data_warnings hourly_premiums clearance_mode strike_mode trail_at hard_sl_multiple exit_mode brokerage_inr
exchange_txn_inr ipft_inr sebi_inr stt_inr stamp_duty_inr gst_inr total_charges_inr is_oos""".split()
