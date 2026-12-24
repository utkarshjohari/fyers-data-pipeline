import pandas as pd
from . import ema5_bb
from ..options_engine import MIN
from ..schema_adapter import Missing


def signals(m,p,result):
    values = {}
    dates = m.spot.index.normalize().unique()
    for s in ema5_bb.signals(m,p,result):
        day = s.entry.normalize()
        pos = dates.searchsorted(day)
        history = dates[max(0,pos-p['lookback']):pos]
        clock = s.entry-day
        try:
            for d in [*history,day]:
                t = d+clock
                if t in values:
                    continue
                values[t] = None
                if t-MIN not in m.spot.index:
                    continue
                for expiry in sorted(m.files):
                    if expiry<t.date():
                        continue
                    rows = m.subset(expiry,'timestamp',t-MIN)
                    if rows.empty:
                        continue
                    if 'iv' not in rows:
                        break
                    price = m.spot.at[t-MIN,'close']
                    atm = rows[(rows.strike-price).abs()==(rows.strike-price).abs().min()]
                    if not atm.empty and atm.iv.gt(0).all():
                        values[t] = atm.iv.mean()
                    break
            current = values[s.entry]
            past = pd.Series([values[d+clock] for d in history],dtype=float).dropna()
            if pd.isna(current) or len(past)<p['coverage']*p['lookback']:
                result.log(s.entry,'MISSING_IV',f'{len(past)} valid past days')
                continue
            rank = 100*(past<=current).mean()
            threshold = p['percentile']
            if (rank<=threshold if threshold<=25 else rank>=threshold):
                yield s
        except Missing as err:
            result.log(s.entry,err.code,str(err))
