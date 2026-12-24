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
        if cfg['cost_regime'] not in ('historical', 'current_2026'):
            raise ValueError('Unknown cost regime')
        if cfg['broker'] not in cfg['brokers'] or cfg['slippage'] not in cfg['presets']:
            raise ValueError('Unknown broker or slippage')
        if cfg['sizing'] not in ('fixed_lots', 'risk_normalized') or cfg['max_lots'] < 1:
            raise ValueError('Invalid sizing')
    elif not cfg['frames'] or not all(isinstance(v, list) and v for v in cfg['grid'].values()):
        raise ValueError('Expected frames and nonempty grid axes')
    return cfg


def variants(cfg):
    grid = cfg['grid']
    for tf, frame in cfg['frames'].items():
        for values in product(*grid.values()):
            yield dict(cfg.get('defaults', {}), timeframe=tf) | frame | dict(zip(grid, values))
