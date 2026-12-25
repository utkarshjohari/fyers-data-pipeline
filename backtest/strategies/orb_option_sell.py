from .base import Signal
from ..options_engine import MIN


def signals(m,p,result):
    bars = m.bars(p)
    for day in m.spot.index.normalize().unique():
        start = day + 555*MIN
        if start not in bars.index or bars.at[start,'is_partial_bar']:
            result.log(start,'MISSING_OPENING_RANGE')
            continue
        a = bars.loc[start]
        count = 0
        for b in m.spot.loc[a.bar_close_ts:start+360*MIN].itertuples():
            if result.busy is not None and b.Index<=result.busy:
                continue
            up,down = b.high>a.high,b.low<a.low
            if not up and not down:
                continue
            if up and down and a.low<=b.open<=a.high:
                result.log(b.Index,'AMBIGUOUS_BREAK')
                continue
            side = 'PE' if b.open>a.high or not down else 'CE'
            stop = a.low if side=='PE' else a.high
            if p['stop']=='midpoint':
                stop = (a.high+a.low)/2
            gap = b.open>a.high or b.open<a.low
            yield Signal(b.Index,b.Index if gap else b.Index+MIN,side,stop,a.to_dict(),
                         size_from_stop=p['stop']=='midpoint')
            count += 1
            if count>=p['max_trades']:
                break
