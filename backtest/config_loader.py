from itertools import product
from pathlib import Path
import sys

try:
    import yaml
except ImportError:
    sys.path.append('/usr/lib/python3/dist-packages')
    import yaml

ROOT = Path(__file__).resolve().parents[1]


def load(name='global', path=None):
    cfg = yaml.safe_load(Path(path or ROOT / 'configs' / (name + '.yaml')).read_text())
    if name == 'global':
        if not 0 < cfg.get('min_bar_coverage', .9) <= 1:
            raise ValueError('Invalid min_bar_coverage')
        gap = cfg.get('max_spot_gap_minutes', 5)
        if type(gap) is not int or gap < 0:
            raise ValueError('Invalid max_spot_gap_minutes')
        attempts = cfg.get('random_max_attempts',15)
        if type(attempts) is not int or attempts < 1:
            raise ValueError('Invalid random_max_attempts')
        if cfg['cost_regime'] not in ('historical', 'current_2026'):
            raise ValueError('Unknown cost regime')
        if cfg['broker'] not in cfg['brokers'] or cfg['slippage'] not in cfg['presets']:
            raise ValueError('Unknown broker or slippage')
        if cfg['sizing'] not in ('fixed_lots', 'risk_normalized') or cfg['max_lots'] < 1:
            raise ValueError('Invalid sizing')
    elif not cfg['frames'] or not all(isinstance(v, list) and v for v in cfg['grid'].values()):
        raise ValueError('Expected frames and nonempty grid axes')
    if name=='stock_extreme_fade':
        for key in ('earnings_blackout_pre_sessions','earnings_blackout_post_sessions'):
            value = cfg.get('defaults',{}).get(key,1)
            if type(value) is not int or value < 0:
                raise ValueError(f'Invalid {key}')
    return cfg


def variants(cfg):
    grid = cfg['grid']
    for tf, frame in cfg['frames'].items():
        for values in product(*grid.values()):
            yield dict(cfg.get('defaults', {}), timeframe=tf) | frame | dict(zip(grid, values))
