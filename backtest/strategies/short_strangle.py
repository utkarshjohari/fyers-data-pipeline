import pandas as pd
from .base import Signal
from ..options_engine import MIN


def signals(m,p,result):
    for day,df in m.spot.groupby(m.spot.index.normalize()):
        t = day + pd.Timedelta(p['time']+':00')
        if result.busy is not None and t<=result.busy:
            continue
        if t not in df.index or t-MIN not in df.index:
            result.log(t,'MISSING_SPOT_BAR')
            continue
        a = df.loc[t-MIN].to_dict()
        yield tuple(Signal(t,t,side,None,a) for side in ('CE','PE'))
