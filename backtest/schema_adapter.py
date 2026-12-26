import logging
import pandas as pd

TZ = 'Asia/Kolkata'
OHLC = ['open', 'high', 'low', 'close']
OPTION = ['strike', 'option_type']
OPTIONAL = ['volume', 'open_interest', 'iv', 'delta', 'gamma', 'theta', 'vega', 'lot_size', 'symbol']


class Missing(ValueError):
    def __init__(self, code, detail='', ts=None):
        self.code, self.ts = code, ts
        super().__init__(detail or code)


def regular_session(frame):
    kept = frame.between_time('09:15', '15:30', inclusive='left')
    if len(frame) != len(kept):
        logging.warning('OUT_OF_SESSION_DROPPED count=%d', len(frame)-len(kept))
    return kept


def rename_columns(df, cfg):
    names = {s.lower(): s for s in df}
    rename = {}
    for key, aliases in cfg['aliases'].items():
        for alias in [key, *aliases]:
            if alias.lower() in names:
                rename[names[alias.lower()]] = key
                break
    df = df.rename(columns=rename)
    if not df.columns.is_unique:
        raise Missing('AMBIGUOUS_COLUMN')
    return df


def adapt(df, cfg, options=False):
    df = rename_columns(df, cfg)
    keys = ['timestamp'] + (OPTION if options else [])
    missing = set(keys + OHLC).difference(df)
    if missing:
        raise Missing('MISSING_COLUMN', str(sorted(missing)))
    ts = df.timestamp
    if pd.api.types.is_numeric_dtype(ts):
        ts = pd.to_datetime(ts, unit=cfg['epoch_unit'], utc=True)
    else:
        ts = pd.to_datetime(ts)
    if ts.dt.tz is None:
        raise Missing('INVALID_TIMEZONE', 'Naive timestamps require explicit localization')
    df['timestamp'] = ts.dt.tz_convert(TZ)
    if ts.isna().any() or not ts.eq(ts.dt.floor('min')).all():
        raise Missing('INVALID_TIMESTAMP')
    for col in OHLC + ['strike', *OPTIONAL[:-1]]:
        if col in df:
            df[col] = pd.to_numeric(df[col], errors='coerce').replace([float('inf'), -float('inf')], float('nan'))
    if options:
        df['option_type'] = df.option_type.str.upper().replace({'CALL':'CE','PUT':'PE','C':'CE','P':'PE'})
        if not df.option_type.isin(['CE','PE']).all() or df.strike.isna().any():
            raise Missing('INVALID_CONTRACT')

    return regular_session(df.set_index('timestamp').sort_index())


def validate_prices(df, options=False):
    bad = (df.high < df[OHLC].max(axis=1)) | (df.low > df[OHLC].min(axis=1)) | (df.low < 0)
    bad |= df[OHLC].isna().any(axis=1)
    if options or 'option_type' in df:
        nonpositive = df[OHLC].le(0).any(axis=1)
        if nonpositive.any():
            df["_nonpositive"] = nonpositive
            logging.warning('CORRUPT_ZERO_EXIT invalid option OHLC count=%d', nonpositive.sum())
        bad |= nonpositive
    df.loc[bad, OHLC] = float('nan')
    return df
