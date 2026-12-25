from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import shutil
import subprocess
import sys
import unittest
from uuid import uuid4
import pandas as pd
from backtest.config_loader import load
from backtest.data_loader import session
from backtest.synthetic import generate
from backtest.run_all import run,MODULES


class EndToEnd(unittest.TestCase):
    def test_synthetic(self):
        root = Path('results')/f'synthetic-test-{uuid4().hex}'
        self.addCleanup(lambda: shutil.rmtree(root) if root.exists() else None)
        output = subprocess.check_output([sys.executable,'-m','backtest.run_all',
                                          '--mode','synthetic','--seed','42','--run-id',root.name],text=True)
        assert Path(output.strip().splitlines()[-1]).resolve()==root.resolve()
        assert 'Variant error' not in output
        assert (root/'summary.md').exists()
        assert 'MISSING_EARNINGS_CALENDAR' in (root/'missing_data_report.md').read_text()
        for name in MODULES:
            folder = root/name
            for f in ['trades.csv','trades.parquet','skipped_trades.csv','metrics_by_config.csv','splits.csv']:
                assert (folder/f).is_file()
            rows = pd.read_parquet(folder/'trades.parquet')
            assert rows.trade_id.is_unique
            assert (root/'audit_samples'/f'{name}_5_random_trades.md').read_text().count('\n## ')==5

    def test_degraded(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            generate(root,days=6,symbols=('NIFTY50','DEMO'))
            for file in (root/'NIFTY50'/'options').glob('*.parquet'):
                df = pd.read_parquet(file).drop(columns=['iv','delta'])
                df = df[df.timestamp.dt.strftime('%H:%M')!='15:15']
                df.to_parquet(file)
            c = load()
            c.update(mode='synthetic',description='Test',strike_range={'NIFTY50':1,'BANKNIFTY':1,'stock':1})
            c['duckdb']['temp_directory'] = str(root/'spill')
            args = SimpleNamespace(strategy='all',mode='synthetic',bucket='all',
                                   config=None,audit_only=False,seed=42)
            path = root/'results'
            with session(c) as db,redirect_stdout(StringIO()):
                run(args,root,path,c,db)
            log = (path/'missing_data_report.md').read_text()
            for code in ['MISSING_IV','MISSING_GREEKS','MISSING_EARNINGS_CALENDAR',
                         'STRIKE_OUT_OF_RANGE','DELAYED_EXIT_BAR','MISSING_FILE']:
                self.assertIn(code,log[:2000])
            assert 'VARIANT_ERROR' not in log
            assert len(pd.read_csv(path/'orb_option_sell'/'trades.csv'))>0

    def test_empty_and_spot(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            c = load()
            c.update(mode='full',description='Empty')
            c['duckdb']['temp_directory'] = str(root/'spill')
            args = SimpleNamespace(strategy='ema5_bb',mode='full',bucket='NIFTY50',
                                   config=None,audit_only=False,seed=42)
            with session(c) as db,redirect_stdout(StringIO()):
                run(args,root,root/'empty',c,db)
                assert 'MISSING_FILE' in (root/'empty'/'missing_data_report.md').read_text()
                generate(root,days=2,symbols=('NIFTY50',))
                args.config = root/'tiny.yaml'
                args.config.write_text("""frames:
  5m: {intraday: true}
grid:
  exit: [r2]
  strike: [atm]
""")
                (root/'NIFTY50'/'options').rename(root/'held_options')
                run(args,root,root/'no_options',c,db)
                skips = pd.read_csv(root/'no_options'/'ema5_bb'/'skipped_trades.csv')
                assert skips.reason.tolist()==['NO_OPTION_FILES']
                args.mode = c['mode'] = 'stage0'
                run(args,root,root/'stage0',c,db)
                rows = pd.read_csv(root/'stage0'/'ema5_bb'/'trades.csv')
                assert len(rows) and set(rows.stage)=={'spot'}
