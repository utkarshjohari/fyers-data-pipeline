"""Run one deterministic five-year Stage 0 variant in an isolated process."""
from pathlib import Path
from resource import getrusage, RUSAGE_SELF
from tempfile import TemporaryDirectory
from time import perf_counter

from .config_loader import load
from .data_loader import session
from .options_engine import Market, simulate
from .strategies import ema5_bb
from .strategies.base import StrategyResult
from .synthetic import generate


def main():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        generate(root, days=1250, symbols=('NIFTY50',), spot_only=True)
        cfg = load()
        cfg['duckdb']['temp_directory'] = str(root/'spill')
        params = load('ema5_bb')['defaults'] | dict(
            timeframe='5m', intraday=True, bb_length=20, exit='r2')
        result = StrategyResult('ema5_bb', 'NIFTY50', 'bench')
        with session(cfg) as db:
            start = perf_counter()
            market = Market(db, root/'NIFTY50', cfg, spot_only=True)
            loaded = perf_counter()
            simulate(market, ema5_bb.signals, params, result, 'spot')
            done = perf_counter()
            print(f'{len(market.spot)} rows, {len(result.trades)} trades, '
                  f'{len(result.skips)} events, load={loaded-start:.3f}s, '
                  f'simulation={done-loaded:.3f}s, '
                  f'Linux process peak RSS={getrusage(RUSAGE_SELF).ru_maxrss/1024:.1f} MiB')


if __name__ == '__main__':
    main()
