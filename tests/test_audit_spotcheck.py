from types import SimpleNamespace
from tests.conftest import Fixture
from backtest.options_engine import execute
from backtest.strategies.ema5_bb import signals
from backtest.audit_spotcheck import receipt


class Audit(Fixture):
    def test_reconcile(self):
        s = next(signals(self.m,self.p,self.r))
        r = SimpleNamespace(**execute(self.m,s,self.p,self.r).fields)
        assert 'net_pnl_inr' in receipt(self.m,r)
        r.net_pnl_inr += 1
        with self.assertRaises(AssertionError):
            receipt(self.m,r)
