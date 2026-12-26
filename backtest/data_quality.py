"""Offline diagnostics. Coverage denominator includes both sides at every spot minute."""
import argparse
import json
import sqlite3
from contextlib import closing

import duckdb
from src.history_settings import MIN_HISTORY_DATE, expected_sessions
from src.actions import converted, load_actions, width, INDICES, expiry_parity
from .config_loader import load, ROOT
from .costs_and_lots import lot
from .schema_adapter import rename_columns
import numpy as np
import pandas as pd


def coverage(rows, spot, step, radius, modes):
    if spot.empty or not step or not np.isfinite(step):
        raise ValueError('COVERAGE_UNAVAILABLE')
    liquid = rows[(rows.close > 0) & (rows.volume > 0)].copy()
    atm = np.floor(liquid.timestamp.map(spot) / step + .5) * step
    offsets = (liquid.strike - atm) / step
    offsets *= liquid.option_type.map({'CE':1,'PE':-1})
    inside = offsets.abs() <= radius + 1e-8
    hits = {}
    for mode in modes:
        if mode.startswith('steps'):
            match = np.isclose(offsets, int(mode[5:]))
        elif mode.startswith('delta'):
            if 'delta' not in liquid:
                hits[mode] = 'MISSING_GREEKS'
                continue
            match = (liquid.delta.abs() - float(mode[5:])).abs() <= .05 + 1e-10
        else:
            raise ValueError(mode)
        unique = liquid.loc[inside & match, ['timestamp','option_type']].drop_duplicates()
        hits[mode] = len(unique) / (2 * len(spot))
    return hits


def targets():
    modes = set()
    for path in (ROOT/'configs').glob('*.yaml'):
        if path.stem != 'global':
            modes.update(load(path.stem)['grid'].get('strike',[]))
    return sorted(m for m in modes if m.startswith(('steps','delta')))


def report(folder, output, cfg, actions, windows=None):
    output.mkdir(parents=True,exist_ok=True)
    symbol = folder.name
    modes = targets()
    spot = rename_columns(pd.read_parquet(folder/'spot_1m.parquet'), cfg).set_index('timestamp').sort_index()
    if not spot.index.is_unique:
        raise ValueError(f'SPOT_DUPLICATES {symbol} {spot.index.duplicated().sum()}')
    if spot.index.tz is None:
        raise ValueError('SPOT_TIMEZONE_MISSING')
    spot.index = spot.index.tz_convert('Asia/Kolkata')
    spot_days = spot.index.strftime('%Y-%m-%d')
    sessions = set(spot_days)
    summary = []
    for file in sorted((folder/'options').glob('expiry=*.parquet')):
        expiry = file.stem.split('=')[1]
        if expiry < MIN_HISTORY_DATE:
            print(symbol,expiry,'BEFORE_MIN_HISTORY_DATE')
            continue
        with duckdb.connect() as db:
            db.execute("SET TimeZone='Asia/Kolkata'")
            rows = db.read_parquet(str(file),hive_partitioning=False).df()
        rows = rename_columns(rows, cfg)
        if rows.empty:
            raise ValueError(f'EMPTY_OPTION_FILE {file}')
        rows['day'] = rows.timestamp.dt.strftime('%Y-%m-%d')
        start = (windows or {}).get(expiry)
        if not start:
            print(symbol,expiry,'WINDOW_START_UNKNOWN using first observed option day')
            start = rows.day.min()
        if start < MIN_HISTORY_DATE:
            print(symbol,expiry,'LOOKBACK_CLAMPED',start,'->',MIN_HISTORY_DATE)
            start = MIN_HISTORY_DATE
        early = rows.day < MIN_HISTORY_DATE
        if early.any():
            print(symbol,expiry,'BEFORE_MIN_HISTORY_DATE',int(early.sum()),'rows')
            rows = rows.loc[~early].copy()
            if rows.empty:
                print(symbol,expiry,'NO_IN_RANGE_OPTION_ROWS')
                continue
        expected = expected_sessions(start,expiry,cfg['holidays'])
        days = sorted(expected | {d for d in sessions if start<=d<=expiry} | set(rows.day))
        monthly = expiry in cfg['monthly_expiries'].get(symbol,[])
        sizes = {}
        for day in days:
            if symbol in INDICES or symbol in cfg['stock_lot_sizes']:
                sizes[day] = lot(cfg,symbol,expiry,monthly,day)
        rows['non_divisible'] = (rows.volume % rows.day.map(sizes)).ne(0).where(
            rows.day.isin(sizes) & rows.volume.notna())
        rows['duplicates'] = rows.duplicated(['timestamp','strike','option_type'])
        rows['zero_prices'] = (rows[['open','high','low','close']]<=0).any(axis=1)
        daily = rows.groupby(['symbol','day']).agg(
            minutes=('timestamp','nunique'), duplicates=('duplicates','sum'),
            zero_prices=('zero_prices','sum'), non_divisible=('non_divisible','sum'),
            missing_volume=('volume',lambda v:v.isna().sum()))
        grid = pd.MultiIndex.from_product([rows.symbol.unique(),days],names=['symbol','day'])
        daily = daily.reindex(grid,fill_value=0).reset_index()
        daily['lot_size'] = daily.day.map(sizes)
        daily['lot_source'] = ('INDEX_SCHEDULE' if symbol in INDICES else
                               'STOCK_SNAPSHOT_UNVERIFIED' if sizes else 'LOT_SIZE_MISSING')
        daily.loc[daily.lot_size.isna(),'non_divisible'] = np.nan
        daily['missing_spot_day'] = ~daily.day.isin(sessions)
        daily['missing_contract_day'] = daily.minutes.eq(0)
        daily.to_csv(output/f'{symbol}_{expiry}.csv',index=False)
        ref = converted(actions,symbol,expiry,spot.loc[spot_days.isin(days),'close'])
        strikes = np.sort(rows.strike.unique())
        step = cfg['steps'].get(symbol)
        if step is None and len(strikes)>1:
            step = np.diff(strikes).min()
        hits = (coverage(rows,ref,step,width(cfg,symbol),modes) if step and len(ref)
                else dict.fromkeys(modes,'COVERAGE_UNAVAILABLE'))
        diagnostics = expiry_parity(rows.set_index('timestamp'),ref,symbol,cfg)
        detail = dict(expiry=expiry,start=start,strikes=len(strikes),low=min(strikes),high=max(strikes),
                      step=step,spot_minutes=len(ref),duplicates=int(rows.duplicates.sum()),
                      zero_prices=int(rows.zero_prices.sum()),missing_spot_days=sorted(expected-sessions),
                      missing_option_days=sorted(expected-set(rows.day)),
                      volume_sample=rows.volume.value_counts().head(10).to_dict(),
                      lot_source=daily.lot_source.iloc[0],non_divisible=daily.non_divisible.sum(min_count=1),
                      **diagnostics,**hits)
        print(symbol,detail)
        summary.append(detail)
    if not summary:
        raise ValueError(f'NO_OPTION_FILES {symbol}')
    pd.DataFrame(summary).to_csv(output/f'{symbol}_summary.csv',index=False)
    return any(row['parity']=='CORP_ACTION_MISMATCH' for row in summary)


def main():
    symbols = json.loads((ROOT/'symbols.json').read_text())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--only-bucket',choices=symbols,action='append')
    args = parser.parse_args()
    cfg, actions = load(), load_actions()
    failed = False
    state = ROOT/'state/checkpoint.sqlite'
    for symbol in args.only_bucket or symbols:
        spec = symbols[symbol]
        folder = ROOT/'data'/spec['bucket']
        if not folder.exists():
            print(symbol,'BUCKET_MISSING')
            failed |= bool(args.only_bucket)
            continue
        windows = {}
        if state.exists():
            with closing(sqlite3.connect(state.as_uri()+'?mode=ro',uri=True)) as db:
                windows = dict(db.execute('SELECT expiry_date,window_start FROM option_expiries WHERE underlying=?',
                                          (spec['fyers'],)))
        failed |= report(folder,ROOT/'results/data_quality',cfg,actions,windows)
    if failed:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
