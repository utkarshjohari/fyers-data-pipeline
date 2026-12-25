from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import pandas as pd
from backtest.config_loader import load
from backtest.data_loader import session
from backtest.options_engine import Market
from backtest.synthetic import generate
from backtest.strategies.base import Signal, StrategyResult


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        generate(cls.root,days=3,symbols=('NIFTY50',))
        cls.cfg = deepcopy(load())
        cls.cfg.update(holidays=[], monthly_expiries={}, stock_lot_sizes={})
        cls.cfg['duckdb']['temp_directory'] = str(cls.root/'spill')
        cls.db = session(cls.cfg)
        cls.addClassCleanup(cls.db.close)
        cls.m = Market(cls.db,cls.root/'NIFTY50',cls.cfg)

    def setUp(self):
        self.p = dict(timeframe='5m',intraday=True,hold=1,exit='time_stop')
        self.t = self.m.spot.index[10]
        self.s = Signal(self.t,self.t,'CE',None,dict(high=10200,low=10100))
        self.r = StrategyResult('ema5_bb','NIFTY50','test')
