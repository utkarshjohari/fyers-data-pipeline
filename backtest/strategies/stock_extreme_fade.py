import numpy as np
import pandas as pd
from .base import Signal
from . import ema5_bb
from ..options_engine import MIN


def gaps(m,p,result):
    previous = None
    for start,day in m.spot.groupby(m.spot.index.normalize()):
        t = start+555*MIN
        if str(start.date()) in m.demergers:
            result.log(t,'DEMERGER_GAP_SUPPRESSED')
            previous = None
        if previous is not None and previous > 0 and t in day.index and (result.busy is None or t>result.busy):
            opening = day.at[t,'open']
            change = opening/previous-1
            if abs(change)>=p['gap']:
                yield Signal(t,t+MIN,'CE' if change>0 else 'PE',None,
                             dict(high=max(opening,previous),low=min(opening,previous)))
        previous = day.close.iloc[-1] if day.index[-1]==t+374*MIN else None


def signals(m,p,result):
    blackout = set()
    if p.get('earnings'):
        root = m.path.parents[1]
        if root.name == 'data' and m.path.parent.name == 'stocks':
            root = root.parent
        file = root/'reference'/'earnings_calendar.csv'
        try:
            calendar = pd.read_csv(file)
            dates = pd.to_datetime(calendar.loc[calendar.symbol==m.symbol,'date'])
            pre = p.get('earnings_blackout_pre_sessions',1)
            post = p.get('earnings_blackout_post_sessions',1)
            for day in dates.dropna():
                event = day.date()
                blackout.add(event)
                for sign,count in [(-1,pre),(1,post)]:
                    cur = event
                    for _ in range(count):
                        cur = np.busday_offset(cur,sign,roll='forward' if sign<0 else 'backward',
                                               busdaycal=m.calendar).item()
                        blackout.add(cur)
        except (OSError,KeyError,AttributeError,ValueError) as err:
            result.log(m.spot.index[0],'MISSING_EARNINGS_CALENDAR',str(err),'warning')
    source = gaps if 'gap' in p else ema5_bb.signals
    for s in source(m,p,result):
        if s.entry.date() in blackout:
            result.log(s.entry,'EARNINGS_BLACKOUT')
        else:
            yield s
