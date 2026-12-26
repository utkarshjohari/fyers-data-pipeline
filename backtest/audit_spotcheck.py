import math
import statistics
import pandas as pd
from src.actions import traded
from .schema_adapter import OHLC
from .costs_and_lots import lot, effective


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
    if r.alert_streak_len and r.stage != 'random' and pd.isna(r.alert_ema5):
        raise AssertionError('Missing alert indicator')
    if pd.notna(r.alert_ema5):
        bars = m.bars({'timeframe':r.timeframe})
        bars = bars.loc[bars.is_valid_bar].loc[:r.alert_bar_start_ist]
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
        if (b.Index != r.alert_bar_start_ist or b.bar_close_ts != r.alert_bar_close_ist
                or b.bar_close_ts > r.trigger_bar_ts_ist or len(history) < n
                or not (bear if r.direction == 'CE' else bull)):
            raise AssertionError('Alert timing or qualification')
        trigger = m.spot.loc[r.trigger_bar_ts_ist]
        level = b.low if bear else b.high
        if not (trigger.low < level if bear else trigger.high > level):
            raise AssertionError('Missing alert break')
        gap = trigger.open < level if bear else trigger.open > level
        if t != r.trigger_bar_ts_ist + pd.Timedelta(minutes=int(not gap)):
            raise AssertionError('Entry timing')
        check(r.initial_spot_stop, b.high if bear else b.low, 'alert stop', 1e-7)
        for x,y in zip([ema,mid+w,mid-w,b.high,b.low],
                       [r.alert_ema5,r.alert_bb_upper,r.alert_bb_lower,r.alert_high,r.alert_low]):
            check(x,y,'alert',1e-6)
    frames = {'spot':m.spot}
    if not spot:
        frames['option'] = m.history(pd.Timestamp(r.expiry_date).date(),r.direction,r.entry_strike)
    for name,frame in frames.items():
        for center in [r.trigger_bar_ts_ist,u]:
            lines.extend([name,frame.loc[center-pd.Timedelta('2min'):center+pd.Timedelta('2min'),OHLC].to_string()])
    sign = 1 if spot and r.direction=='PE' else -1
    direction = 1 if r.direction == 'PE' else -1
    entry = m.spot.at[t,'open']
    check(entry,r.entry_spot,'entry spot',1e-7)
    spot_bar = m.spot.loc[u]
    expected_spot = spot_bar.open
    risk = abs(entry-r.initial_spot_stop) if pd.notna(r.initial_spot_stop) else None
    if spot and r.exit_reason == 'spot_alert_sl' and r.stop_mode == 'touch':
        stop = r.initial_spot_stop
        if r.breakeven and risk:
            prior = m.spot.loc[t:u].iloc[:-1]
            favorable = prior.low if direction < 0 else prior.high
            if (direction*(favorable-entry) >= risk).any():
                stop = entry
        if direction*(expected_spot-stop)>0:
            expected_spot = stop
    if spot and r.exit_reason in ('ema5_touch','bb_mid_touch'):
        bars = m.bars({'timeframe':r.timeframe})
        closes = bars.loc[bars.is_valid_bar & (bars.bar_close_ts <= u),'close']
        target = closes.iloc[0]
        if r.exit_reason == 'ema5_touch':
            for close in closes.iloc[1:]:
                target = (2*target+close)/3
        else:
            target = statistics.mean(closes.iloc[-int(r.bb_length):])
        if direction*(expected_spot-target)<0:
            expected_spot = target
    elif spot and r.exit_reason.startswith('r'):
        target = entry + direction*risk*float(r.exit_reason[1:])
        if direction*(expected_spot-target)<0:
            expected_spot = target
    if not spot_bar.low <= expected_spot <= spot_bar.high:
        raise AssertionError('Spot fill outside candle')
    check(expected_spot,r.exit_spot,'exit spot',1e-7)
    raw = frames['spot' if spot else 'option'].at[t,'open']
    end = r.exit_spot if spot else r.exit_option_price_raw
    if not spot:
        prev = t-pd.Timedelta(minutes=1)
        if (t.hour,t.minute) == (9,15):
            prior = m.spot.index.get_loc(t)-1
            if prior < 0:
                raise AssertionError('Missing previous session for opening quote')
            prev = m.spot.index[prior].normalize()+pd.Timedelta(minutes=929)
        quote = frames['option'].loc[prev]
        delta = quote.get('delta')
        if pd.notna(delta):
            check(delta,r.entry_delta,'delta',1e-8)
        elif pd.notna(r.entry_delta):
            raise AssertionError('Unexpected delta')
        check(raw,r.entry_option_price_raw,'raw entry')
        opt = frames['option'].loc[u]
        expected = opt.open
        if r.exit_reason=='option_hard_sl':
            hard = r.entry_fill_price*r.hard_sl_multiple
            if pd.notna(r.trail_at) and u > r.trail_at:
                hard = r.entry_fill_price
            expected = max(opt.open,hard)
        elif r.exit_reason=='credit_target':
            expected = min(opt.open,r.entry_fill_price*(1-float(r.exit_mode[6:])))
        if not opt.low <= expected <= opt.high:
            raise AssertionError('Option fill outside candle')
        check(end,expected,'raw exit',1e-7)
    preset = c['presets'][c['slippage']]
    enabled = not spot or c['futures_view']
    def impact(x):
        return max(preset['floor'],preset.get('points',x*preset.get('fraction',0))) if enabled else 0
    a,b = raw+sign*impact(raw),end-sign*impact(end)
    lines.append(f'Entry {raw} + ({sign} × {impact(raw)}) = {a}')
    lines.append(f'Exit {end} - ({sign} × {impact(end)}) = {b}')
    check(a,r.entry_fill_price,'entry')
    check(b,r.exit_fill_price,'exit')
    expiry = t.date() if spot else pd.Timestamp(r.expiry_date).date()
    expected_lot = lot(c,r.symbol,expiry,is_monthly=True if spot else m.monthly(expiry),trade_date=t)
    check(r.lot_size,expected_lot,'lot_size',0)
    units = expected_lot*r.num_lots
    pts = (b-a)*sign
    if risk:
        check(r.spot_r_multiple,direction*(expected_spot-entry)/risk,'spot R',1e-7)
    elif pd.notna(r.spot_r_multiple):
        raise AssertionError('Unexpected spot R')
    if not spot:
        if r.option_risk_basis == 'hard_sl':
            premium_risk = a*(r.hard_sl_multiple-1)
        else:
            premium_risk = risk*abs(delta if pd.notna(delta) and delta else c['fallback_delta'])
            premium_risk *= traded(m.actions, r.symbol, t, expiry, 1.0)
        if premium_risk:
            check(r.option_r_multiple,pts/premium_risk,'option R',1e-7)
        elif pd.notna(r.option_r_multiple):
            raise AssertionError('Unexpected option R')
    lines.append(f'Spot R {r.spot_r_multiple}, option R {r.option_r_multiple}')
    gross = pts*units
    sell,buy = (a*units,b*units) if sign<0 else (b*units,a*units)
    turn = sell+buy
    idx = int(spot)
    date = str((t if sign<0 else u).date()) if r.cost_regime=='historical' else '9999'
    buy_day = str((u if sign<0 else t).date()) if r.cost_regime=='historical' else '9999'
    stt = c['stt'][max(k for k in c['stt'] if k<=date)][idx]
    values = {}
    def line(key,expr,value):
        check(getattr(r,key),value,key)
        lines.append(f'{key} = {expr} = {value:.8f}')
        values[key] = value
    line('gross_pnl_pts',f'({b} - {a}) × {sign}',pts)
    line('gross_pnl_inr',f'{pts} × {units}',gross)
    for key,base,rate in [('brokerage',2,c['brokers'][c['broker']]),('stt',sell,stt),
                          ('sebi',turn,c['sebi']),('stamp_duty',buy,c['stamp'][idx])]:
        rate = rate if enabled else 0
        line(key+'_inr',f'{base} × {rate}',base*rate)
    for key,label in [('exchange','exchange_txn'),('ipft','ipft')]:
        sr = effective(c[key],date)[idx] if enabled else 0
        br = effective(c[key],buy_day)[idx] if enabled else 0
        line(label+'_inr',f'{sell} × {sr} + {buy} × {br}',sell*sr+buy*br)
    taxable = sum(values[k+'_inr'] for k in ['brokerage','exchange_txn','ipft','sebi'])
    line('gst_inr',f"{taxable} × {c['gst']}",taxable*c['gst'])
    fees = [v for k,v in values.items() if k not in ('gross_pnl_pts','gross_pnl_inr')]
    total = sum(fees)
    line('total_charges_inr',' + '.join(map(str,fees)),total)
    line('net_pnl_inr',f'{gross} - {total}',gross-total)
    return '\n'.join(lines+['```',''])
