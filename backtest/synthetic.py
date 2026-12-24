import numpy as np
import pandas as pd
from .schema_adapter import TZ


def generate(root,seed=42,days=8,symbols=('NIFTY50','BANKNIFTY','DEMO'), spot_only=False, start='2025-08-21'):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start, periods=days,tz=TZ)
    for symbol in symbols:
        path = root/symbol if symbol!='DEMO' else root/'stocks'/symbol
        (path/'options').mkdir(parents=True)
        frames = []
        step = 100 if symbol=='BANKNIFTY' else 50
        for j,day in enumerate(dates):
            idx = pd.date_range(day+pd.Timedelta('9h15m'),periods=375,freq='min')
            x = np.arange(375)
            y = 10000 + 150*(-1)**j + 6*np.sin(x/8) + rng.normal(0,.4,375)
            for n,side in [(110,1),(185,-1),(265,1),(330,-1)]:
                y[n:n+12] += side*np.repeat([45,75,66], [5,5,2])
            frames.append(pd.DataFrame(dict(timestamp=idx,open=y,high=y+1,low=y-1,
                                            close=y+.2,volume=100)))
        spot = pd.concat(frames,ignore_index=True)
        spot.to_parquet(path/'spot_1m.parquet',compression='zstd')
        if spot_only:
            continue
        expiries = (['2025-08-28','2025-09-02','2025-09-09'] if symbol=='NIFTY50'
                    else ['2025-08-28','2025-09-30'])
        for expiry in expiries:
            z = spot[spot.timestamp.dt.strftime('%Y-%m-%d')<=expiry]
            if z.empty:
                continue
            legs = []
            radius = 9 if symbol == 'DEMO' else 5
            for offset in range(-radius,radius+1):
                strike = np.floor(z.open/step+.5)*step+step*offset
                for side,sign in [('CE',1),('PE',-1)]:
                    diff = sign*(z.open-strike)
                    extrinsic = 40 - (np.arange(len(z))%375)*.06
                    premium = np.logaddexp(0,diff/30)*30 + extrinsic
                    legs.append(pd.DataFrame(dict(timestamp=z.timestamp,strike=strike,
                        symbol=symbol+expiry+strike.astype(str)+side,option_type=side,
                        open=premium,high=premium+2,low=premium-2,close=premium+.1,
                        volume=20,oi=250,delta=sign/(1+np.exp(-diff/70)),
                        iv=.15+.01*(z.timestamp.dt.day%7),gamma=.01,theta=-2,vega=1)))
            pd.concat(legs,ignore_index=True).to_parquet(path/'options'/f'expiry={expiry}.parquet',
                                                        compression='zstd')
