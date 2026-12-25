import numpy as np
import pandas as pd
from types import SimpleNamespace
from backtest.config_loader import load
from backtest.options_engine import Market, regime
from tests.conftest import Fixture


class Isolation(Fixture):
    def test_fixture_isolation(self):
        assert self.cfg['holidays'] == []
        assert self.cfg['monthly_expiries'] == {}


def test_real_calendar():
    cfg = load()
    for symbol in ('NIFTY50', 'BANKNIFTY'):
        dates = cfg['monthly_expiries'][symbol]
        assert dates == sorted(set(dates))
        assert all(pd.Timestamp(d).weekday() < 5 and d not in cfg['holidays'] for d in dates)
        assert {'2025-08-28', '2025-09-30'} <= set(dates)
    assert '2024-11-27' in cfg['monthly_expiries']['BANKNIFTY']
    assert '2024-11-28' in cfg['monthly_expiries']['NIFTY50']
    assert [regime(d) for d in ('2024-11-19','2024-11-20','2025-08-31','2025-09-01')] == [
        'bank_weeklies','thursday','thursday','tuesday']
    m = SimpleNamespace(calendar=np.busdaycalendar(holidays=cfg['holidays']))
    assert Market.dte(m, pd.Timestamp('2025-08-26'), pd.Timestamp('2025-08-28').date()) == 1
