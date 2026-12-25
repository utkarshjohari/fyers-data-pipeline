from copy import copy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from backtest.audit_spotcheck import receipt
from backtest.costs_and_lots import size, charges
from backtest.data_loader import read, resample
from backtest.metrics import metrics
from backtest.options_engine import MIN, execute, simulate
from backtest.schema_adapter import Missing, OHLC
from backtest.strategies.ema5_bb import Machine, signals
from tests.conftest import Fixture


class Integrity(Fixture):
    def setUp(self):
        super().setUp()
        self.m = copy(self.m)
        self.m.spot = self.m.spot.copy()
        self.m.cfg = self.cfg.copy()
        self.m.frames, self.m.features = {}, {}

    def test_first_minute(self):
        machine = Machine({})
        machine.complete(dict(close=25, low=20, high=26, upper=15, lower=5,
                              ema5=10, bar_close_ts=self.t))
        row = SimpleNamespace(open=22, low=19)
        assert machine.trigger(self.t-MIN, row) is None
        assert machine.trigger(self.t, row).entry == self.t+MIN

    def test_stub_preserves_alert(self):
        for tf in ('30m','60m'):
            m = self.m
            m.spot.iloc[:375, :4] = [100,101,99,100]
            m.spot.iloc[375:,:4] = [95,96,94,95]
            p = dict(timeframe=tf, bb_length=3)
            bars = m.bars(p)
            stub = bars.iloc[(bars.index.date == self.t.date()).sum()-1]
            assert stub.is_session_stub and not stub.is_incomplete_bar
            features = m.indicators(p)
            alert = features.index[features.index.date == self.t.date()][-1]
            features.loc[alert,['upper','ema5']] = 98
            event = next(signals(m,p,self.r))
            assert event.entry == m.spot.index[375]
            assert event.alert['bar_start_ts'] == alert
            self.r.busy = stub.bar_close_ts
            assert not list(signals(m,p,self.r))
            self.r.busy = None

    def test_hours_and_coverage(self):
        df = self.m.spot.iloc[:375].drop(self.t)
        outside = df.iloc[:3].copy()
        outside.index = df.index[0] + pd.to_timedelta([-1,375,2000],unit='min')
        with self.assertLogs(level='WARNING') as logs:
            daily = resample(pd.concat([df,outside]),'1D',.9)
        assert 'count=3' in logs.output[0]
        assert len(daily)==1 and daily.iloc[0].is_valid_bar
        assert daily.iloc[0].is_incomplete_bar and daily.iloc[0].coverage == 374/375
        assert self.m.bars(dict(timeframe='1D')).is_valid_bar.all()
        assert not resample(df.iloc[:300],'1D',.9).iloc[0].is_valid_bar

    def test_duplicate_and_utc(self):
        path = self.root/'duplicates.parquet'
        df = self.m.spot.iloc[[0,0]].reset_index()
        df.timestamp = df.timestamp.dt.tz_convert('UTC')
        df['ticker'] = 'XYZ'
        df.to_parquet(path)
        with self.assertLogs(level='WARNING') as logs:
            clean = read(self.db,path,self.cfg)
        assert 'DUPLICATE_BAR_DROPPED' in logs.output[0]
        assert list(clean.symbol)==['XYZ'] and clean.index[0]==self.m.spot.index[0]
        df.loc[0,'volume'] += 1
        df.to_parquet(path)
        with pytest.raises(Missing) as err:
            read(self.db,path,self.cfg)
        assert err.value.code=='DUPLICATE_BAR'

    def test_partial_delta(self):
        m = self.m
        e = min(m.files)
        quotes = m.snapshot(e,self.t-MIN,'CE').copy()
        quotes.iloc[0,quotes.columns.get_loc('delta')] = float('nan')
        m.snapshot = lambda *_: quotes
        args = self.s, self.p|dict(strike='delta0.3'), m.spot.at[self.t,'open'], self.r
        assert pd.notna(m.select(*args)[3].delta)
        assert self.r.skips[-1].reason=='PARTIAL_GREEKS_NA'
        quotes['delta'] = float('nan')
        with pytest.raises(Missing) as err:
            m.select(*args)
        assert err.value.code=='MISSING_GREEKS'

    def test_gap_policy(self):
        m = self.m
        m.spot = m.spot.drop(self.t+MIN)
        m.spot.loc[self.t+2*MIN,OHLC] = float('nan')
        row = execute(m,self.s,self.p,self.r).fields
        assert row['exit_ts_ist']==self.t+5*MIN
        assert 'missing_minutes=2' in self.r.skips[-1].detail
        m.cfg['max_spot_gap_minutes'] = 1
        with pytest.raises(Missing) as err:
            execute(m,self.s,self.p,self.r)
        assert err.value.code=='MISSING_SPOT_BAR'

    def test_holiday(self):
        m = self.m
        t = m.spot.index[374]
        m.spot = m.spot.drop(m.spot.index[375:750])
        s = replace(self.s,trigger=t,entry=t)
        row = execute(m,s,self.p|dict(intraday=False),self.r,'spot').fields
        assert row['exit_ts_ist']==m.spot.index[379]
        assert 'CALENDAR_GAP_WARNING' in row['data_warnings']

    def test_completed_targets(self):
        for mode in ('ema5_touch','bb_mid_touch'):
            self.m.spot.loc[self.t:,OHLC] = [100,101,99,100]
            self.m.indicators = lambda p: pd.DataFrame(dict(
                bar_close_ts=[self.t,self.t+5*MIN,self.t+10*MIN],
                ema5=[90,99.5,120], mid=[90,99.5,120]))
            trade = execute(self.m,self.s,self.p|dict(exit=mode),self.r,'spot').fields
            assert trade['exit_ts_ist']==self.t+5*MIN and trade['exit_spot']==99.5

    def test_tie(self):
        other = replace(self.s,side='PE')
        def leg(m,s,p,result,stage,trail=None):
            reason = 'option_hard_sl' if s.side=='PE' else 'credit_target'
            return SimpleNamespace(fields=dict(exit_ts_ist=self.t,exit_reason=reason,trail=trail))
        with patch('backtest.options_engine.execute',leg):
            simulate(self.m,lambda *_:[(self.s,other)],dict(trail_other=True),self.r)
        assert self.r.trades[0]['trail']==self.t

    def test_r_and_receipt(self):
        s = replace(self.s,stop=self.m.spot.at[self.t,'open']+100)
        for p in (self.p,self.p|dict(hard_sl=2)):
            r = SimpleNamespace(**execute(self.m,s,p,self.r).fields)
            risk = r.entry_fill_price if 'hard_sl' in p else 100*abs(r.entry_delta)
            assert r.option_r_multiple==pytest.approx(r.gross_pnl_pts/risk)
            assert r.spot_r_multiple==pytest.approx((r.entry_spot-r.exit_spot)/100)
            receipt(self.m,r)
            for attr in ('option_r_multiple','spot_r_multiple','entry_fill_price','exit_spot'):
                with pytest.raises(AssertionError):
                    receipt(self.m,SimpleNamespace(**(vars(r)|{attr:getattr(r,attr)+1})))

    def test_costs_and_curves(self):
        c = self.cfg|dict(sizing='risk_normalized',cost_regime='historical')
        assert size(c,50,0,None)==0
        assert size(c,50,100,float('nan'))==2
        assert charges(c,10000,0,'2024-09-30')['stt_inr']==6.25
        assert charges(c,10000,0,'2024-10-01')['stt_inr']==10
        row = execute(self.m,self.s,self.p,self.r).fields
        row['net_pnl_inr'] = -100
        dates = [self.t.date()-pd.Timedelta(days=1)]
        stats = metrics(pd.DataFrame([row,row|dict(config_id='other')]),dates,c)
        assert stats['max_drawdown_inr']==100
        assert stats['sharpe']==pytest.approx(-(126**.5))
        assert metrics(pd.DataFrame(),dates,c)['max_drawdown_inr']==0

    def test_decimal_boundary(self):
        m = self.m
        m.cfg['steps'] = {m.symbol: .1}
        e = min(m.files)
        df = pd.DataFrame(dict(timestamp=[self.t-MIN,self.t],strike=[.3,.3],
                               option_type=['CE','CE'])).set_index('timestamp')
        lookup = df.reset_index().set_index(['timestamp','option_type','strike'])
        m.chain = lambda _: (df,lookup)
        m.snapshot = lambda *_: df.iloc[:1]
        s = replace(self.s,alert=dict(high=.1+.2,low=.1))
        assert m.select(s,self.p|dict(strike='alert_boundary'),.2)[2]==.3

    def test_opening_uses_prior_close(self):
        m = self.m
        t = m.spot.index[375]
        s = replace(self.s,trigger=t,entry=t)
        e = min(m.files)
        df,_ = m.chain(e)
        previous = df.loc[m.spot.index[374]]
        spot = previous.strike.min()
        q = m.select(s,self.p,spot)[3]
        assert q.name[0]==m.spot.index[374]

    def test_expiry_parameters(self):
        from backtest.strategies.expiry_day_decay import signals as decay
        p = dict(time='09:20',days=5)
        pair = next(decay(self.m,p,self.r))
        assert p==dict(time='09:20',days=5)
        assert pair[0].entry==self.m.spot.index[5]
        assert pair[0].required_dte==5
        assert self.m.select(pair[0],p,self.m.spot.open.iloc[5])[1]==5

    def test_indicator_tampering(self):
        event = next(signals(self.m,self.p,self.r))
        r = SimpleNamespace(**execute(self.m,event,self.p,self.r).fields)
        r.alert_ema5 += 2
        with pytest.raises(AssertionError):
            receipt(self.m,r)

    def test_vector_scan_matches_minutes(self):
        for tf in ('5m','30m','60m','75m'):
            p = dict(timeframe=tf, bb_length=5)
            model = Machine(p)
            expected = []
            features = self.m.indicators(p)
            for bar in self.m.bars(p).itertuples():
                for minute in self.m.spot.loc[bar.Index:bar.bar_close_ts-MIN].itertuples():
                    event = model.trigger(minute.Index,minute)
                    if event:
                        expected.append((event.trigger,event.entry,event.side))
                        break
                if bar.is_valid_bar:
                    model.complete(features.loc[bar.Index].to_dict())
            actual = [(s.trigger,s.entry,s.side) for s in signals(self.m,p,self.r)]
            assert actual==expected
            if tf=='5m':
                assert actual

    def test_regimes(self):
        from backtest.options_engine import regime
        assert [regime(d) for d in ['2024-11-19','2024-11-20','2025-08-31','2025-09-01']] == [
            'bank_weeklies','thursday','thursday','tuesday']
        row = execute(self.m,self.s,self.p|dict(min_dte=6),self.r).fields
        assert row['entry_regime']=='thursday' and row['expiry_regime']=='tuesday'

    def test_partial_ohlc_and_zero_close(self):
        from backtest.strategies.stock_extreme_fade import gaps
        path = self.root/'partial.parquet'
        df = self.m.spot.iloc[:1].reset_index()
        df['close'] = float('nan')
        df.to_parquet(path)
        assert read(self.db,path,self.cfg)[OHLC].isna().all().all()
        self.m.spot = self.m.spot.iloc[:750].copy()
        self.m.spot.at[self.m.spot.index[374],'close'] = 0
        assert not list(gaps(self.m,dict(gap=.02),self.r))

    def test_orb_first_break(self):
        from backtest.strategies.orb_option_sell import signals as orb
        m = self.m
        m.spot.iloc[:15,:4] = [100,101,99,100]
        m.spot.iloc[15,:4] = [100,102,100,101]
        p = dict(timeframe='15m',stop='opposite',max_trades=1)
        s = next(orb(m,p,self.r))
        assert s.trigger==m.spot.index[15] and s.entry==m.spot.index[16]
        assert s.alert['high']==101 and s.stop==99

    def test_iv_only_completed_minutes(self):
        from backtest.strategies.iv_regime_mr import signals as iv
        t = self.m.spot.index[760]
        event = replace(self.s,trigger=t,entry=t)
        p = dict(coverage=1,lookback=2,percentile=70)
        times = self.m.spot.index[[9,384,759,760]]
        chain = pd.DataFrame(dict(strike=10000,iv=[.1,.2,.3,.01]),index=times)
        self.m.chain = lambda _: (chain,None)
        with patch('backtest.strategies.iv_regime_mr.ema5_bb.signals',return_value=[event]):
            assert list(iv(self.m,p,self.r))==[event]
            chain.at[t,'iv'] = .9
            self.m.features.clear()
            assert list(iv(self.m,p,self.r))==[event]
            chain.at[t-MIN,'iv'] = .15
            self.m.features.clear()
            assert not list(iv(self.m,p,self.r))

    def test_tie_real_quotes(self):
        m = self.m
        legs = self.s,replace(self.s,side='PE')
        p = self.p|dict(exit='credit0.5',hard_sl=2,trail_other=True)
        contracts = {}
        for s in legs:
            e,_,k,_,_ = m.select(s,p,m.spot.at[self.t,'open'])
            prices = m.contract(e,s.side,k)
            row = prices[self.t]
            contracts[s.side] = {self.t:row._replace(
                high=row.open*(3 if s.side=='PE' else 1.1),low=.01)}
        m.contract = lambda e,side,k: contracts[side]
        for pair in (legs,legs[::-1]):
            self.r.trades.clear()
            simulate(m,lambda *_:[pair],p,self.r)
            by_side = {r['direction']:r for r in self.r.trades}
            assert by_side['CE']['trail_at']==self.t
            assert by_side['CE']['exit_reason']=='credit_target'
            assert by_side['PE']['exit_reason']=='option_hard_sl'

        row = contracts['CE'][self.t]
        contracts['CE'][self.t] = row._replace(high=3*row.open)
        for pair in (legs,legs[::-1]):
            self.r.trades.clear()
            simulate(m,lambda *_:[pair],p,self.r)
            assert len(self.r.trades)==2
            for trade in self.r.trades:
                assert trade['exit_ts_ist']==self.t
                assert trade['exit_reason']=='option_hard_sl'
                assert trade['exit_option_price_raw']==2*trade['entry_fill_price']

        # A leg that survives the trigger bar can stop at breakeven a minute later.
        contracts['CE'][self.t] = row._replace(low=.9*row.open)
        contracts['CE'][self.t+MIN] = row._replace(open=.9*row.open,low=.8*row.open)
        contracts['CE'][self.t+2*MIN] = row._replace(high=3*row.open)
        self.r.trades.clear()
        simulate(m,lambda *_:[legs],p,self.r)
        ce,pe = self.r.trades
        assert pe['exit_ts_ist']==self.t
        assert ce['exit_ts_ist']==self.t+MIN
        assert ce['exit_option_price_raw']==ce['entry_fill_price']
