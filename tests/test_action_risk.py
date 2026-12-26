from dataclasses import replace
from types import SimpleNamespace

import pytest

from backtest.audit_spotcheck import receipt
from backtest.options_engine import Market, execute
from backtest.schema_adapter import OHLC
from backtest.synthetic import generate
from tests.conftest import Fixture


class ActionRisk(Fixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        generate(cls.root, days=3, symbols=('DEMO',))
        cls.cfg.update(stock_lot_sizes={'DEMO': 10}, sizing='risk_normalized',
                       target_risk_inr=1750, max_lots=100)

    def trade(self, factor, from_stop=False, overnight=False):
        m = Market(self.db, self.root/'stocks'/'DEMO', self.cfg)
        if overnight:
            m.actions = {'DEMO': {'2025-08-22': ('bonus', factor, 'adjusted_by_exchange')}}
        else:
            m.actions = {'DEMO': {'2025-10-01': ('split', factor, 'unadjusted')}}
            m.spot[OHLC] = m.spot[OHLC] / factor
        basis = 1 if overnight else factor
        signal = replace(self.s, stop=10200/basis, size_from_stop=from_stop,
                         alert={'high':10200/basis,'low':10100/basis})
        if overnight:
            late = m.spot.index[370]
            signal = replace(signal,trigger=late,entry=late)
        params = self.p | dict(intraday=False,hold=80) if overnight else self.p
        self.market = m
        return execute(m,signal,params,self.r).fields

    def test_factor_invariant_sizing(self):
        for from_stop in (False,True):
            trades = [self.trade(f,from_stop) for f in (1,2,5)]
            assert 0 < trades[0]['num_lots'] < 100
            assert len({t['num_lots'] for t in trades}) == 1

    def test_factor_invariant_option_r(self):
        trades = [self.trade(f) for f in (1,2,5)]
        assert trades[0]['option_r_multiple'] != 0
        for t in trades[1:]:
            assert t['entry_strike'] == trades[0]['entry_strike']
            assert t['option_r_multiple'] == pytest.approx(trades[0]['option_r_multiple'])

    def test_exchange_adjusted_hold(self):
        base = self.trade(1,overnight=True)
        adjusted = self.trade(2,overnight=True)
        assert str(adjusted['exit_ts_ist'].date()) == '2025-08-22'
        assert adjusted['num_lots'] == base['num_lots']
        assert adjusted['option_r_multiple'] == pytest.approx(base['option_r_multiple'])

    def test_action_receipts(self):
        for factor in (1, 2, 5):
            trade = SimpleNamespace(**self.trade(factor))
            assert trade.option_risk_basis == 'delta'
            assert 'net_pnl_inr' in receipt(self.market, trade)

    def test_missing_previous_spot_with_split(self):
        m = Market(self.db, self.root/'stocks'/'DEMO', self.cfg)
        m.actions = {'DEMO': {'2025-10-01': ('split', 2, 'unadjusted')}}
        m.spot[OHLC] = m.spot[OHLC] / 2
        prev = m.spot.index[9]
        m.spot = m.spot.drop(prev)
        m.select(self.s, self.p, m.spot.at[self.t, 'open'], self.r)
        assert any(s.reason == 'PARITY_CHECK_UNAVAILABLE' and s.timestamp == prev
                   and s.severity == 'warning' for s in self.r.skips)
