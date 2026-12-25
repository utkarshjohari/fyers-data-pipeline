from datetime import timedelta

import pandas as pd

from src.actions import converted
from . import ema5_bb
from ..options_engine import MIN
from ..schema_adapter import Missing, TZ


def nearest(rows, spot):
    distance = (rows.strike - spot.reindex(rows.index)).abs()
    return rows.loc[distance.eq(distance.groupby(level=0).transform('min'))].copy()


def atm_iv(m, expiry):
    """Keep only nearest strikes per batch, then resolve ties across batches."""
    key = ('atm_iv',expiry)
    if key in m.features:
        return m.features[key]
    frame,_ = m.chain(expiry)
    spot = converted(m.actions,m.symbol,expiry,m.spot.close)
    if isinstance(frame,pd.DataFrame):
        rows = nearest(frame[['strike','iv']],spot) if 'iv' in frame else pd.DataFrame(index=frame.index.unique())
    else:
        names = {name.lower():name for name in frame.columns}
        columns = []
        for field in ('timestamp','strike','iv'):
            name = next((names[k.lower()] for k in [field,*m.cfg['aliases'][field]]
                         if k.lower() in names),None)
            if name is None and field!='iv':
                raise Missing('MISSING_COLUMN',field)
            source = '"' + name.replace('"','""') + '"' if name else 'NULL'
            columns.append(f'{source} AS "{field}"')
        candidates = []
        for batch in frame.project(','.join(columns)).to_arrow_reader(65536):
            part = batch.to_pandas()
            ts = part.pop('timestamp')
            if pd.api.types.is_numeric_dtype(ts):
                ts = pd.to_datetime(ts,unit=m.cfg['epoch_unit'],utc=True)
            else:
                ts = pd.to_datetime(ts)
                if ts.dt.tz is None:
                    raise Missing('INVALID_TIMEZONE')
            part.index = ts.dt.tz_convert(TZ)
            part = part.apply(pd.to_numeric,errors='coerce')
            candidates.append(nearest(part,spot))
        rows = nearest(pd.concat(candidates),spot) if candidates else pd.DataFrame()
    if 'iv' in rows:
        valid = rows.iv.gt(0) & rows.iv.lt(float('inf'))
        series = rows.iv.groupby(level=0).mean().where(valid.groupby(level=0).all())
    else:
        series = pd.Series(index=rows.index,dtype=float)
    m.features[key] = series
    return series


def signals(m,p,result):
    values = {}
    dates = m.spot.index.normalize().unique()
    for s in ema5_bb.signals(m,p,result):
        day = s.entry.normalize()
        pos = dates.searchsorted(day)
        history = dates[max(0,pos-p['lookback']):pos]
        for ex in m.demergers:
            if ex <= str(day.date()):
                history = history[history >= ex]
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
                    if expiry > t.date()+timedelta(days=p.get('iv_max_calendar_days',45)):
                        break
                    series = atm_iv(m,expiry)
                    if t-MIN in series.index:
                        values[t] = series.at[t-MIN]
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
