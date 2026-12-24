from tests.conftest import Fixture
from backtest.config_loader import variants,load
from backtest.synthetic import generate
from backtest.options_engine import Market,simulate
from backtest.strategies import short_strangle,orb_option_sell,iv_regime_mr,stock_extreme_fade,expiry_day_decay


class Others(Fixture):
    def test_stock(self):
        generate(self.root,days=5,symbols=('DEMO',),start='2025-08-20')
        m = Market(self.db,self.root/'stocks'/'DEMO',self.cfg)
        p = list(variants(load('stock_extreme_fade')))[-2]
        simulate(m,stock_extreme_fade.signals,p,self.r)
        assert any(t['exit_reason']=='pre_expiry_exit' for t in self.r.trades)
        assert all(t['dte_at_entry'] > self.cfg['physical_guard'] for t in self.r.trades)
        assert any(s.reason=='MISSING_EARNINGS_CALENDAR' for s in self.r.skips)

    def test_signals(self):
        for mod in [short_strangle,orb_option_sell,iv_regime_mr,expiry_day_decay]:
            self.setUp()
            p = next(variants(load(mod.__name__.split('.')[-1])))
            p.update(lookback=2,percentile=60,days=5)
            simulate(self.m,mod.signals,p,self.r)
            assert self.r.trades,(mod,self.r.skips[:2])
