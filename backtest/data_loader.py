from pathlib import Path
import tempfile
import duckdb
import pandas as pd

from .schema_adapter import adapt, OHLC, OPTIONAL, Missing

MINUTES = {f'{n}m': n for n in (1,5,15,30,60,75)} | {'1D':375}


def session(cfg):
    settings = cfg['duckdb'].copy()
    path = Path(settings['temp_directory'])
    try:
        path.mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryFile(dir=path):
            pass
    except OSError:
        settings['temp_directory'] = tempfile.mkdtemp(prefix='backtest-spill-')
        print('DuckDB spill fallback', settings['temp_directory'])
    db = duckdb.connect()
    for k in ('memory_limit','threads','temp_directory','max_temp_directory_size'):
        db.execute(f'SET {k} = ?', [settings[k]])
    db.execute("SET TimeZone='Asia/Kolkata'")
    return db


def read(db, path, cfg, options=False):
    if not path.is_file():
        raise Missing('MISSING_FILE', str(path))
    reader = db.read_parquet(str(path), hive_partitioning=False).to_arrow_reader(65536)
    chunks = [adapt(batch.to_pandas(),cfg,options) for batch in reader]
    if not chunks:
        raise Missing('EMPTY_FILE',str(path))
    frame = pd.concat(chunks).sort_index()
    keys = ['timestamp','option_type','strike']
    duplicate = (frame.reset_index()[keys].duplicated().any() if options
                 else frame.index.has_duplicates)
    if duplicate:
        raise Missing('DUPLICATE_BAR',str(path))
    return frame


def diagnose(db, path, cfg, options):
    relation = db.read_parquet(str(path), hive_partitioning=False)
    print(path, dict(zip(relation.columns,map(str,relation.types))))
    df = read(db, path, cfg, options)
    print(len(df), df.index.min(), df.index.max(), 'null rates',
          df.reindex(columns=OHLC + OPTIONAL).isna().mean().to_dict())


def resample(df, tf):
    n = MINUTES[tf]
    start = df.index.normalize() + pd.Timedelta(minutes=555)
    offset = (df.index - start) // pd.Timedelta(minutes=n)
    groups = df.groupby(start + pd.to_timedelta(offset*n, unit='min'))
    out = groups.agg(open=('open','first'), high=('high','max'), low=('low','min'),
                     close=('close','last'))
    if 'volume' in df:
        out['volume'] = groups.volume.sum(min_count=1)
    out.index.name = 'bar_start_ts'
    out['bar_start_ts'] = out.index
    end = out.index + pd.Timedelta(minutes=n)
    bell = out.index.normalize() + pd.Timedelta(minutes=930)
    out['bar_close_ts'] = end.where(end <= bell, bell)
    out['is_partial_bar'] = groups[OHLC].count().min(axis=1) != n
    return out
