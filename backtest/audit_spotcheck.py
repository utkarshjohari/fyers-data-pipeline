import math
import statistics
import pandas as pd
from .schema_adapter import OHLC


def check(actual, expected, label, tol=.01):
    if not math.isclose(actual,expected,rel_tol=0,abs_tol=tol):
        raise AssertionError(f'{label}: ledger {actual}, independently calculated {expected}')


def sample(df,seed):
    if df.empty:
        return df
    shuffled = df.sample(frac=1,random_state=seed)
    chosen = []
    for mask in (shuffled.net_pnl_inr>0,
                 (shuffled.net_pnl_inr<0)&shuffled.exit_reason.str.endswith('sl'),
                 shuffled.direction=='CE', shuffled.direction=='PE',
                 (shuffled.dte_at_entry==0)|(shuffled.trigger_bar_ts_ist==shuffled.entry_ts_ist),
                 shuffled.net_pnl_inr.notna()):
        for idx in shuffled[mask].index:
            if idx not in chosen and len(chosen)<5:
                chosen.append(idx)
                if len(chosen)<5 and not mask.all():
                    break
    return df.loc[chosen]


def receipt(m,r):
    c = m.cfg
    spot = r.stage=='spot'
    t,u = r.entry_ts_ist,r.exit_ts_ist
    lines = [f'## {r.trade_id} · {r.symbol} · {r.direction} · {r.stage}',
             f'{r.config_id} | {t} → {u} | {r.exit_reason} | {r.entry_contract_symbol}', '','```']
    if pd.notna(r.alert_ema5):
        bars = m.bars({'timeframe':r.timeframe})
        bars = bars.loc[~bars.is_partial_bar].loc[:r.alert_bar_start_ist]
        n = int(r.bb_length)
        history = []
        lines.append('Alert history IST | High Low EMA5 BB upper BB lower | qualification')
        for i,b in enumerate(bars.itertuples()):
            ema = (2*ema+b.close)/3 if history else b.close
            history.append(b.close)
            if i < len(bars)-max(4,int(r.alert_streak_len)+3):
                continue
            mid = statistics.mean(history[-n:])
            w = statistics.pstdev(history[-n:])*r.bb_std
            wick = r.clearance_mode=='wick'
            bear = (b.low if wick else b.close)>max(ema,mid+w)
            bull = (b.high if wick else b.close)<min(ema,mid-w)
            action = 'arm/replace CE' if bear else 'arm/replace PE' if bull else '-'
            if len(history)<n:
                action = 'warming up'
            lines.append(f'{b.Index} {b.high:.6f} {b.low:.6f} {ema:.8f} {mid+w:.8f} {mid-w:.8f} {action}')
        for x,y in zip([ema,mid+w,mid-w,b.high,b.low],
                       [r.alert_ema5,r.alert_bb_upper,r.alert_bb_lower,r.alert_high,r.alert_low]):
            check(x,y,'alert',1e-6)
    frames = {'spot':m.spot}
    if not spot:
        chain,_ = m.chain(pd.Timestamp(r.expiry_date).date())
        frames['option'] = chain[(chain.strike==r.entry_strike)&(chain.option_type==r.direction)]
    for name,frame in frames.items():
        for center in [r.trigger_bar_ts_ist,u]:
            lines.extend([name,frame.loc[center-pd.Timedelta('2min'):center+pd.Timedelta('2min'),OHLC].to_string()])
    sign = 1 if spot and r.direction=='PE' else -1
    raw = frames['spot' if spot else 'option'].at[t,'open']
    end = r.exit_spot if spot else r.exit_option_price_raw
    if not spot:
        check(raw,r.entry_option_price_raw,'raw entry')
        opt = frames['option'].loc[u]
        expected = opt.open
        if r.exit_reason=='option_hard_sl':
            hard = r.entry_fill_price*r.hard_sl_multiple
            if pd.notna(r.trail_at) and u>r.trail_at:
                hard = r.entry_fill_price
            expected = max(opt.open,hard)
        elif r.exit_reason=='credit_target':
            expected = min(opt.open,r.entry_fill_price*(1-float(r.exit_mode[6:])))
        check(end,expected,'raw exit')
    preset = c['presets'][c['slippage']]
    enabled = not spot or c['futures_view']
    def impact(x):
        return max(preset['floor'],preset.get('points',x*preset.get('fraction',0))) if enabled else 0
    a,b = raw+sign*impact(raw),end-sign*impact(end)
    lines.append(f'Entry {raw} + ({sign} × {impact(raw)}) = {a}')
    lines.append(f'Exit {end} - ({sign} × {impact(end)}) = {b}')
    check(a,r.entry_fill_price,'entry')
    check(b,r.exit_fill_price,'exit')
    units = r.lot_size*r.num_lots
    pts = (b-a)*sign
    gross = pts*units
    sell,buy = (a*units,b*units) if sign<0 else (b*units,a*units)
    turn = sell+buy
    idx = int(spot)
    date = str((t if sign<0 else u).date()) if r.cost_regime=='historical' else '9999'
    stt = c['stt'][max(k for k in c['stt'] if k<=date)][idx]
    values = {}
    def line(key,expr,value):
        check(getattr(r,key),value,key)
        lines.append(f'{key} = {expr} = {value:.8f}')
        values[key] = value
    line('gross_pnl_pts',f'({b} - {a}) × {sign}',pts)
    line('gross_pnl_inr',f'{pts} × {units}',gross)
    for key,base,rate in [('brokerage',2,c['brokers'][c['broker']]),('stt',sell,stt),
                          ('exchange_txn',turn,c['exchange'][idx]),('ipft',turn,c['ipft']),
                          ('sebi',turn,c['sebi']),('stamp_duty',buy,c['stamp'][idx])]:
        rate = rate if enabled else 0
        line(key+'_inr',f'{base} × {rate}',base*rate)
    taxable = sum(values[k+'_inr'] for k in ['brokerage','exchange_txn','ipft','sebi'])
    line('gst_inr',f"{taxable} × {c['gst']}",taxable*c['gst'])
    fees = list(values.values())[2:]
    total = sum(fees)
    line('total_charges_inr',' + '.join(map(str,fees)),total)
    line('net_pnl_inr',f'{gross} - {total}',gross-total)
    return '\n'.join(lines+['```',''])
