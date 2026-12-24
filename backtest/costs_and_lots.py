import math


def effective(table, day):
    return table[max(d for d in table if d <= str(day)[:10])]


def lot(cfg, symbol, expiry, is_monthly=None, trade_date=None):
    day = str(expiry)[:10]
    if symbol not in cfg['lots']:
        value = cfg['stock_lot_sizes'].get(symbol, 1)
        return effective(value, day) if isinstance(value, dict) else value
    schedule = cfg['lots'][symbol]
    if symbol == 'NIFTY50' and is_monthly is None:
        if '2024-12-20' <= day <= '2025-02-26':
            raise ValueError(f'Ambiguous NIFTY50 expiry type for {day}')
    if is_monthly is not False and trade_date is not None and int(day[5:7]) % 3 == 0:
        for revision in schedule['revisions']:
            if day >= revision['from_expiry'] and str(trade_date)[:10] < revision['effective']:
                if is_monthly is None and symbol == 'NIFTY50':
                    raise ValueError(f'Ambiguous long-dated contract {day}')
                return revision['prior']
    table = schedule['monthly'] if is_monthly else schedule.get('weekly',schedule['monthly'])
    return effective(table, day)


def size(cfg, units, width, delta, premium_risk=None):
    n = cfg['fixed_lots']
    if cfg['sizing'] == 'risk_normalized':
        if delta is None or not math.isfinite(delta) or delta == 0:
            delta = cfg['fallback_delta']
        risk = (abs(delta) * width if premium_risk is None else premium_risk) * units
        if not math.isfinite(risk) or risk <= 0:
            return 0
        n = math.floor(cfg['target_risk_inr']/risk) if risk else 0
    return min(cfg['max_lots'], n)


def slip(cfg, price):
    p = cfg['presets'][cfg['slippage']]
    return max(p['floor'], p['points'] if 'points' in p else price*p['fraction'])


def charges(cfg, sell, buy, day, futures=False, intrinsic=0, orders=2, buy_day=None):
    rates = effective(cfg['stt'], day) if cfg['cost_regime']=='historical' else cfg['stt'][max(cfg['stt'])]
    i = int(futures)
    turnover = buy + sell
    fee = cfg['brokers'][cfg['broker']] * orders
    def both_sides(key):
        table = cfg[key]
        if cfg['cost_regime'] == 'current_2026':
            return turnover * table[max(table)][i]
        return sell * effective(table,day)[i] + buy * effective(table,buy_day or day)[i]

    txn = both_sides('exchange')
    fund = both_sides('ipft')
    sebi = turnover * cfg['sebi']
    items = dict(brokerage_inr=fee, exchange_txn_inr=txn, ipft_inr=fund, sebi_inr=sebi,
                 stt_inr=sell*rates[i]+intrinsic*rates[2], stamp_duty_inr=buy*cfg['stamp'][i],
                 gst_inr=(fee+txn+fund+sebi)*cfg['gst'])
    return items | {'total_charges_inr':sum(items.values())}
