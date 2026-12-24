import math


def effective(table, day):
    return table[max(d for d in table if d <= str(day)[:10])]


def lot(cfg, symbol, expiry):
    if symbol in cfg['lots']:
        return effective(cfg['lots'][symbol], expiry)
    value = cfg['stock_lot_sizes'].get(symbol, 1)
    return effective(value, expiry) if isinstance(value, dict) else value


def size(cfg, units, width, delta):
    n = cfg['fixed_lots']
    if cfg['sizing'] == 'risk_normalized':
        risk = abs(delta or cfg['fallback_delta']) * width * units
        n = math.floor(cfg['target_risk_inr']/risk) if risk else 0
    return min(cfg['max_lots'], n)


def slip(cfg, price):
    p = cfg['presets'][cfg['slippage']]
    return max(p['floor'], p['points'] if 'points' in p else price*p['fraction'])


def charges(cfg, sell, buy, day, futures=False, intrinsic=0, orders=2):
    rates = effective(cfg['stt'], day) if cfg['cost_regime']=='historical' else cfg['stt'][max(cfg['stt'])]
    i = int(futures)
    turnover = buy + sell
    fee = cfg['brokers'][cfg['broker']] * orders
    txn = turnover * cfg['exchange'][i]
    fund = turnover * cfg['ipft']
    sebi = turnover * cfg['sebi']
    items = dict(brokerage_inr=fee, exchange_txn_inr=txn, ipft_inr=fund, sebi_inr=sebi,
                 stt_inr=sell*rates[i]+intrinsic*rates[2], stamp_duty_inr=buy*cfg['stamp'][i],
                 gst_inr=(fee+txn+fund+sebi)*cfg['gst'])
    return items | {'total_charges_inr':sum(items.values())}
