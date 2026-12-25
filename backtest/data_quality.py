"""Offline diagnostics. Coverage denominator includes both sides at every spot minute."""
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
