"""Translate adjusted spot into the strike basis of one expired contract."""
import csv
import math
from datetime import date
from pathlib import Path

import pandas as pd

REFERENCE = Path(__file__).resolve().parents[1] / 'reference'
INDICES = {'NIFTY50', 'BANKNIFTY'}


def width(settings, symbol):
    value = settings['strike_range'][symbol if symbol in INDICES else 'stock']
    if type(value) is not int or value < 1:
        raise ValueError('INVALID_STRIKE_RANGE')
    return value


def load_actions(path=REFERENCE/'corporate_actions.csv'):
    actions = {}
    with path.open(newline='') as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != ['symbol','ex_date','type','price_factor','strike_policy']:
            raise ValueError('INVALID_ACTION_SCHEMA')
        for row in reader:
            symbol, ex, kind, raw, policy = row.values()
            factor = float(raw)
            date.fromisoformat(ex)
            events = actions.setdefault(symbol, {})
            if (not symbol or symbol != symbol.strip().upper() or ex in events
                    or kind not in {'split','bonus','demerger','rights','other'}
                    or policy not in {'adjusted_by_exchange','unadjusted'}
                    or not math.isfinite(factor) or factor <= 0
                    or (kind == 'demerger' and factor != 1)):
                raise ValueError(f'INVALID_ACTION {symbol} {ex}')
            events[ex] = (kind, factor, policy)
    return actions


def traded(actions, symbol, day, expiry, price):
    if symbol in INDICES:
        return price
    for ex, (kind, factor, policy) in actions.get(symbol, {}).items():
        if (kind != 'demerger' and str(day)[:10] < ex
                and (str(expiry)[:10] < ex or policy == 'unadjusted')):
            price *= factor
    return price


def converted(actions, symbol, expiry, series):
    if symbol in INDICES or not actions.get(symbol):
        return series
    days = series.index.strftime('%Y-%m-%d')
    factors = {d: traded(actions, symbol, d, expiry, 1.) for d in days.unique()}
    return series * days.map(factors).to_numpy()


def intrinsic(actions, symbol, day, expiry, price, strike, side):
    diff = traded(actions, symbol, day, expiry, price) - strike
    return max(0., {'CE': diff, 'PE': -diff}[side])


def forwards(bars):
    if not {'volume','close','option_type','strike'} <= set(bars):
        return pd.Series(dtype=float)
    liquid = bars.loc[(bars.volume > 0) & (bars.close > 0)]
    prices = liquid.set_index(['strike','option_type'], append=True).close.unstack()
    if not {'CE','PE'} <= set(prices):
        return pd.Series(dtype=float)
    spread = (prices.CE - prices.PE).dropna()
    best = spread[spread.abs().groupby(level=0).rank(method='first') == 1]
    return (best + best.index.get_level_values(1).to_numpy()).droplevel(1)


def parity(bars, spot, tolerance):
    estimates = forwards(bars)
    if estimates.empty or pd.isna(spot) or spot <= 0:
        return 'PARITY_CHECK_UNAVAILABLE'
    if ((estimates / spot - 1).abs() > tolerance).any():
        return 'CORP_ACTION_MISMATCH'


def expiry_parity(bars, spot, symbol, settings):
    """One forward per liquid timestamp, matched to valid converted spot."""
    limit = settings['parity_threshold']['index' if symbol in INDICES else 'stock']
    minimum = settings['min_parity_pairs']
    maximum = settings['parity_max_bad_fraction']
    if type(minimum) is not int or minimum < 1 or not 0 <= maximum <= 1 or not limit > 0:
        raise ValueError('INVALID_PARITY_SETTINGS')
    clean = bars.reset_index()
    clean = clean[~clean.duplicated(['timestamp','strike','option_type'],keep=False)]
    estimates = forwards(clean.set_index('timestamp'))
    deviation = (estimates / spot.where(spot > 0).reindex(estimates.index) - 1).abs().dropna()
    median = deviation.median()
    fraction = (deviation > limit).mean()
    if len(deviation) < minimum:
        reason = 'PARITY_CHECK_UNAVAILABLE'
    elif median > limit or fraction > maximum:
        reason = 'CORP_ACTION_MISMATCH'
    else:
        reason = 'OK'
    return dict(parity=reason, paired_minutes=len(deviation), median_deviation=median,
                bad_fraction=fraction, max_deviation=deviation.max(),
                min_strike=bars.strike.min(), max_strike=bars.strike.max(),
                min_spot=spot.min(), max_spot=spot.max())
