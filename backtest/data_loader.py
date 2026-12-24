from pathlib import Path
import logging
import tempfile
import duckdb
import pandas as pd

from .schema_adapter import regular_session, validate_prices, adapt, OHLC, OPTIONAL, Missing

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
    relation = db.read_parquet(str(path), hive_partitioning=False)
    return read_relation(relation, path, cfg, options)


def read_relation(relation, path, cfg, options, filtered=False):
    reader = relation.to_arrow_reader(65536)
    chunks = [adapt(batch.to_pandas(),cfg,options) for batch in reader]
    if not chunks:
        if filtered:
            return adapt(relation.limit(0).df(),cfg,options)
        raise Missing('EMPTY_FILE',str(path))
    # Batch conversion is bounded, concatenation still materializes the file.
    frame = pd.concat(chunks)
    del chunks
    if frame.empty:
        return frame
    keys = ['timestamp','option_type','strike']
    if frame.index.has_duplicates:
        data = frame.reset_index()
        keys = keys if options else ['timestamp']
        repeated = data.duplicated(keys, keep=False)
        if repeated.any():
            rows = data.loc[repeated, keys + [x for x in OHLC + OPTIONAL if x in data]]
            unique = rows.drop_duplicates()
            if unique.duplicated(keys).any():
                raise Missing('DUPLICATE_BAR', str(path))
            logging.warning('DUPLICATE_BAR_DROPPED count=%d path=%s', len(rows)-len(unique), path)
            frame = data.drop_duplicates(keys).set_index('timestamp')
    return validate_prices(frame.sort_index(), options)


def diagnose(db, path, cfg, options):
    relation = db.read_parquet(str(path), hive_partitioning=False)
    print(path, dict(zip(relation.columns,map(str,relation.types))))
    df = read(db, path, cfg, options)
    print(len(df), df.index.min(), df.index.max(), 'null rates',
          df.reindex(columns=OHLC + OPTIONAL).isna().mean().to_dict())


def resample(df, tf, min_bar_coverage=1.0):
    df = regular_session(df).sort_index().dropna(subset=OHLC)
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
    expected = (out.bar_close_ts - out.index) / pd.Timedelta(minutes=1)
    out['coverage'] = groups.size() / expected
    out['is_session_stub'] = expected < n
    out['is_incomplete_bar'] = out.coverage < 1
    out['is_partial_bar'] = out.is_session_stub | out.is_incomplete_bar
    out['is_valid_bar'] = ~out.is_session_stub & (out.coverage >= min_bar_coverage)
    return out


def option_dates(db, paths, cfg):
    """Read only the timestamp column, once per file, for coverage denominators."""
    days = set()
    for path in paths:
        try:
            rel = db.read_parquet(str(path),hive_partitioning=False)
            names = {s.lower():s for s in rel.columns}
            key = next(names[k.lower()] for k in ['timestamp',*cfg['aliases']['timestamp']]
                       if k.lower() in names)
            for batch in rel.project(duckdb.ColumnExpression(key)).to_arrow_reader(65536):
                times = batch.column(0).to_pandas()
                if pd.api.types.is_numeric_dtype(times):
                    times = pd.to_datetime(times,unit=cfg['epoch_unit'],utc=True)
                else:
                    times = pd.to_datetime(times)
                index = pd.DatetimeIndex(times.dt.tz_convert('Asia/Kolkata').dropna().unique())
                regular = index.indexer_between_time('09:15','15:30',include_end=False)
                days.update(index[regular].normalize().unique().date)
        except (StopIteration, ValueError, TypeError, duckdb.Error) as err:
            logging.warning('OPTION_COVERAGE_UNAVAILABLE %s %s',path,err)
    return days
