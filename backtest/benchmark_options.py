"""Isolated Linux RSS smoke test for large option expiries. No vendor data."""
import argparse
from pathlib import Path
from resource import RUSAGE_SELF, getrusage
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .config_loader import load
from .data_loader import session
from .options_engine import Market, execute
from .schema_adapter import TZ
from .strategies.base import Signal, StrategyResult


def generate(root):
    path = root/'NIFTY50'
    (path/'options').mkdir(parents=True)
    rng = np.random.default_rng(42)
    times = pd.DatetimeIndex([t for day in pd.bdate_range(end='2025-08-28', periods=22, tz=TZ)
                              for t in pd.date_range(day+pd.Timedelta('9h15min'), periods=375, freq='min')])
    spot = 24000 + rng.normal(0, 2, len(times)).cumsum()
    pd.DataFrame(dict(timestamp=times, open=spot, high=spot+1, low=spot-1, close=spot)).to_parquet(
        path/'spot_1m.parquet')
    file = path/'options/expiry=2025-08-28.parquet'
    writer = None
    # Group strikes in row groups so contract filters can prune unrelated rows.
    for strike in range(19000, 29001, 50):
        for side, sign in [('CE',1),('PE',-1)]:
            x = sign*(spot-strike)
            price = np.logaddexp(0,x/120)*120 + rng.uniform(1,5,len(x))
            tick = rng.random(len(x))
            frame = pd.DataFrame(dict(timestamp=times, strike=strike, option_type=side,
                symbol=f'NIFTY25AUG{strike}{side}', open=price, high=price+tick, low=price-tick,
                close=price+tick*.5, volume=rng.integers(1,50000,len(x)),
                oi=rng.integers(1,10000000,len(x)), iv=rng.uniform(.1,.5,len(x)),
                delta=sign/(1+np.exp(-x/500)), gamma=rng.random(len(x))*.01,
                theta=-rng.random(len(x))*10, vega=rng.random(len(x))*20))
            table = pa.Table.from_pandas(frame, preserve_index=False)
            if writer is None:
                writer = pq.ParquetWriter(file,table.schema,compression='zstd',use_dictionary=False)
            writer.write_table(table)
    writer.close()
    # Same shape for a second expiry, to exercise eviction and peak cache residency.
    (file.parent/'expiry=2025-09-30.parquet').hardlink_to(file)


def measure(root):
    cfg = load()
    cfg['duckdb']['temp_directory'] = str(root/'spill')
    with session(cfg) as db:
        m = Market(db,root/'NIFTY50',cfg,spot_only=False)
        size = min(f.stat().st_size for f in m.files.values())/2**20
        if not 200 <= size <= 400:
            raise ValueError(f'Unexpected file size {size:.2f} MiB')
        start = perf_counter()
        def show(label):
            rss = getrusage(RUSAGE_SELF).ru_maxrss/1024
            print(f'{label}: {size:.2f} MiB/file, peak {rss:.1f} MiB ({rss/size:.2f}x), '
                  f'{perf_counter()-start:.2f}s', flush=True)
            return rss
        show('spot loaded')
        for e in sorted(m.files):
            m.chain(e)
            show(str(e))
            for i in range(32):
                rows = m.contract(e,'CE',23200+i*50)
                assert len(rows)==8250
        t = m.spot.index[10]
        trade = execute(m,Signal(t,t,'CE',None,dict(high=24100,low=23900)),
                        dict(timeframe='5m',intraday=True,hold=1),StrategyResult('bench',m.symbol,'1'))
        if trade.fields['expiry_date'] != min(m.files):
            raise AssertionError('Wrong expiry')
        print(m.chain.cache_info(),m.contract.cache_info())
        if show('64 contract requests + full trade') > 3*size:
            raise SystemExit('RSS exceeds 3x one file')


if __name__ == '__main__':
    import subprocess
    import sys
    parser = argparse.ArgumentParser()
    parser.add_argument('--generate',type=Path)
    parser.add_argument('--measure',type=Path)
    args = parser.parse_args()
    if args.generate:
        generate(args.generate)
    elif args.measure:
        measure(args.measure)
    else:
        with TemporaryDirectory() as temp:
            for phase in ('--generate','--measure'):
                subprocess.run([sys.executable,'-m','backtest.benchmark_options',phase,temp],check=True)
