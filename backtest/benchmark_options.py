"""Isolated Linux RSS smoke test for large option expiries. No vendor data."""
import argparse
import shutil
import duckdb
from unittest.mock import patch
from .strategies import iv_regime_mr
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


def generate(root,layout):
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
    for side, sign in [('CE',1),('PE',-1)]:
        for strike in range(19000, 29001, 50):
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
            writer.write_table(table,row_group_size=8192)
    writer.close()
    # Same shape for a second expiry, to exercise eviction and peak cache residency.
    if layout=='timestamp':
        sorted_file = file.with_suffix('.sorted')
        with duckdb.connect() as db:
            db.execute("SET threads=2")
            db.execute("SET memory_limit='768MB'")
            db.execute("SET temp_directory=?", [str(root/'spill')])
            db.execute('''COPY (SELECT * FROM read_parquet(?) ORDER BY timestamp,strike,option_type)
                          TO ? (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 8192)''',
                       [str(file),str(sorted_file)])
        sorted_file.replace(file)
    shutil.copyfile(file,file.parent/'expiry=2025-09-30.parquet')


def measure(root):
    cfg = load()
    cfg['duckdb']['temp_directory'] = str(root/'spill')
    with session(cfg) as db:
        m = Market(db,root/'NIFTY50',cfg,spot_only=False)
        size = min(f.stat().st_size for f in m.files.values())/2**20
        if not 200 <= size <= 400:
            raise ValueError(f'Unexpected file size {size:.2f} MiB')
        start = perf_counter()
        last = start
        def show(label):
            nonlocal last
            now = perf_counter()
            rss = getrusage(RUSAGE_SELF).ru_maxrss/1024
            print(f'{label}: {size:.2f} MiB/file, peak {rss:.1f} MiB ({rss/size:.2f}x), '
                  f'{now-last:.3f}s phase, {now-start:.3f}s total', flush=True)
            last = now
            return rss
        show('spot loaded')
        for e in sorted(m.files):
            m.chain(e)
            show(str(e))
            for i in range(32):
                rows = m.contract(e,'CE',23200+i*50)
                assert len(rows)==8250
        t = m.spot.index[10]
        show('64 contract requests')
        signal = Signal(t,t,'CE',None,dict(high=24100,low=23900))
        for phase in ('cold','cached'):
            m.select(signal,{},m.spot.at[t,'open'])
            show('select '+phase)
        end = m.spot.index[-365]
        event = Signal(end,end,'CE',None,signal.alert)
        for phase in ('cold','cached'):
            with patch.object(iv_regime_mr.ema5_bb,'signals',return_value=[event]):
                result = StrategyResult('iv',m.symbol,'1')
                list(iv_regime_mr.signals(m,dict(lookback=21,coverage=1,percentile=60),result))
                assert not result.skips
            show('iv_regime_mr '+phase)
        trade = execute(m,Signal(t,t,'CE',None,dict(high=24100,low=23900)),
                        dict(timeframe='5m',intraday=True,hold=1),StrategyResult('bench',m.symbol,'1'))
        if trade.fields['expiry_date'] != min(m.files):
            raise AssertionError('Wrong expiry')
        print(m.chain.cache_info(),m.contract.cache_info())
        if show('full trade') > 3*size:
            raise SystemExit('RSS exceeds 3x one file')


if __name__ == '__main__':
    import subprocess
    import sys
    parser = argparse.ArgumentParser()
    parser.add_argument('--generate',type=Path)
    parser.add_argument('--measure',type=Path)
    parser.add_argument('--layout',choices=['strike','timestamp'],default='strike')
    args = parser.parse_args()
    if args.generate:
        generate(args.generate,args.layout)
    elif args.measure:
        measure(args.measure)
    else:
        for layout in ('strike','timestamp'):
            print(layout+' sorted',flush=True)
            with TemporaryDirectory() as temp:
                for phase in ('--generate','--measure'):
                    subprocess.run([sys.executable,'-m','backtest.benchmark_options',phase,temp,
                                    '--layout',layout],check=True)
