from types import SimpleNamespace
from tests.conftest import Fixture
from backtest.strategies.ema5_bb import Machine,signals
from backtest.options_engine import execute,MIN


class EMA(Fixture):
    def test_overwrite(self):
        m = Machine({})
        for i in range(5):
            bar = dict(close=25,low=20-i,high=26,upper=15,lower=5,ema5=10,bar_close_ts=self.t)
            m.complete(bar)
        row = SimpleNamespace(open=22,low=16.5)
        assert not m.trigger(self.t+MIN,row)
        row.low = 15
        s = m.trigger(self.t+2*MIN,row)
        assert s.alert==bar and s.streak==5 and s.entry==self.t+3*MIN

    def test_cancel(self):
        bar = dict(close=25,low=12,high=26,upper=15,lower=5,ema5=10)
        for mode in ['wick','close']:
            m = Machine(dict(clearance_mode=mode))
            m.complete(bar)
            assert bool(m.active_alert)==(mode=='close')
            m.complete(bar|dict(close=9))
            assert not m.active_alert

    def test_future(self):
        before = list(signals(self.m,self.p,self.r))
        assert before
        first = execute(self.m,before[0],self.p,self.r).fields
        from copy import copy
        other = copy(self.m)
        other.frames,other.features = {},{}
        other.spot = self.m.spot.iloc[:375]
        assert list(signals(other,self.p,self.r))==[s for s in before if s.entry.date()==self.t.date()]
        assert execute(other,before[0],self.p,self.r).fields==first

    def test_gap_and_tie(self):
        from dataclasses import replace
        price = self.m.spot.at[self.t,'open']
        for stop in (price-10,price+.1):
            s = replace(self.s,stop=stop)
            trade = execute(self.m,s,self.p|dict(exit='r1.5'),self.r,'spot').fields
            assert trade['exit_reason']=='spot_alert_sl'
            assert trade['exit_fill_price']==max(price,stop)

    def test_option_gap_and_same_minute_stop(self):
        from backtest.costs_and_lots import slip
        m = self.m
        e,_,k,_,_ = m.select(self.s,self.p,m.spot.at[self.t,'open'])
        prices = m.contract(e,'CE',k)
        t = self.t+MIN
        original = prices[t]
        try:
            prices[t] = original._replace(open=500.,high=550.,low=.01)
            params = self.p|dict(exit='credit0.5',hard_sl=1.5)
            row = execute(m,self.s,params,self.r).fields
            assert row['exit_reason']=='option_hard_sl'
            assert row['exit_fill_price']==500+slip(m.cfg,500)
        finally:
            prices[t] = original

    def test_warmup(self):
        for field in ('upper','lower','ema5'):
            machine = Machine({})
            bar = dict(close=25,low=20,high=26,upper=15,lower=5,ema5=10)
            bar[field] = float('nan')
            machine.complete(bar)
            assert not machine.active_alert
