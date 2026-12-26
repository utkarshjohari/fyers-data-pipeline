from dataclasses import replace
from datetime import date
from tempfile import TemporaryDirectory
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from backtest.audit_spotcheck import receipt
from backtest.data_loader import option_dates
from backtest.options_engine import Market, MIN, execute, simulate
from backtest.run_all import benchmark
from backtest.schema_adapter import Missing, OHLC, validate_prices
from backtest.strategies import short_strangle,expiry_day_decay,stock_extreme_fade,orb_option_sell
from tests.conftest import Fixture


class Guards(Fixture):
    def setUp(self):
        super().setUp()
        self.m = Market(self.db,self.m.path,self.cfg.copy())

    def test_monthly(self):
        for day in ('2025-01-24','2025-04-23'):
            last = date.fromisoformat(day)
            first = last-pd.Timedelta(days=7)
            self.m.files = {first:None,last:None}
            self.m.cfg['complete_expiry_months'] = {'NIFTY50':[day[:7]]}
            assert self.m.monthly(last) and not self.m.monthly(first)
            self.m.cfg['complete_expiry_months'] = {}
            with self.assertLogs(level='WARNING') as logs:
                assert self.m.monthly(last) is None
            assert 'INCOMPLETE_EXPIRY_MONTH' in logs.output[0]
            self.m.cfg['monthly_expiries'] = {'NIFTY50':[day]}
            assert self.m.monthly(last)
        self.m.symbol = 'BANKNIFTY'
        assert self.m.monthly(last)

    def test_vendor_mismatch(self):
        e,d,k,q,lookup = self.m.select(self.s,self.p,self.m.spot.at[self.t,'open'])
        q = q.copy()
        q['lot_size'] = 1
        self.m.select = lambda *_:(e,d,k,q,lookup)
        with pytest.raises(Missing) as err:
            execute(self.m,self.s,self.p,self.r)
        assert err.value.code=='LOT_SIZE_MISMATCH'

    def test_zero_exit(self):
        prices = pd.DataFrame({key:[0,.05] for key in OHLC})
        checked = validate_prices(prices,True)[OHLC]
        assert checked.iloc[0].isna().all() and checked.iloc[1].eq(.05).all()
        e,_,k,_,_ = self.m.select(self.s,self.p,self.m.spot.at[self.t,'open'])
        with TemporaryDirectory() as temp:
            path = Path(temp)/'NIFTY50'
            (path/'options').mkdir(parents=True)
            self.m.spot.to_parquet(path/'spot_1m.parquet')
            frame = pd.read_parquet(self.m.files[e])
            t = self.t+5*MIN
            frame.loc[(frame.timestamp==t)&(frame.strike==k)&(frame.option_type=='CE'),OHLC] = 0
            frame.to_parquet(path/'options'/self.m.files[e].name)
            with pytest.raises(Missing) as err:
                execute(Market(self.db,path,self.cfg),self.s,self.p,self.r)
            assert err.value.ts==t
        assert err.value.code=='CORRUPT_ZERO_EXIT'

    def test_replay_warnings(self):
        def run(m,s,p,r,stage,trail=None):
            r.log(self.t,'SPOT_GAP_WARNING',s.side,'warning')
            return SimpleNamespace(fields=dict(exit_reason='option_hard_sl',exit_ts_ist=self.t))
        legs = self.s,replace(self.s,side='PE')
        with patch('backtest.options_engine.execute',run):
            simulate(self.m,lambda *_:[legs],dict(trail_other=True),self.r)
        assert sorted(s.detail for s in self.r.skips)==['CE','PE']

    def test_pair_sizing(self):
        self.m.cfg.update(sizing='risk_normalized',target_risk_inr=15000)
        self.m.spot.loc[self.t-MIN,OHLC] = self.m.spot.at[self.t-MIN,"close"]
        for source in (short_strangle,expiry_day_decay):
            p = self.p|dict(days=5,time='09:25',hard_sl=2)
            pair = next(source.signals(self.m,p,self.r))
            assert pair[0].alert['high']==pair[0].alert['low']
            self.r.trades.clear()
            simulate(self.m,lambda *_:[pair],p,self.r)
            assert len(self.r.trades)==2
            for r in self.r.trades:
                assert r['num_lots']==min(10,int(7500/(r['entry_fill_price']*r['lot_size'])))
            self.r.busy = None

    def test_earnings(self):
        self.m.spot = self.m.spot.iloc[:1]
        for n in (1,2):
            calendar = pd.DataFrame(dict(symbol=['NIFTY50'],date=['2025-08-25']))
            sessions = pd.bdate_range('2025-08-20',periods=7,tz='Asia/Kolkata')
            events = [replace(self.s,entry=t) for t in sessions]
            p = dict(earnings=True,gap=.02,earnings_blackout_pre_sessions=n,
                     earnings_blackout_post_sessions=n)
            with patch('pandas.read_csv',return_value=calendar),patch.object(
                    stock_extreme_fade,'gaps',return_value=events):
                actual = list(stock_extreme_fade.signals(self.m,p,self.r))
            assert actual==events[:3-n]+events[4+n:]

    def test_breakeven_audit(self):
        self.m.spot.loc[self.t,OHLC] = [100,101,89,91]
        self.m.spot.loc[self.t+MIN,OHLC] = [95,102,94,100]
        s = replace(self.s,stop=110)
        r = SimpleNamespace(**execute(self.m,s,self.p|dict(breakeven=True),self.r,'spot').fields)
        assert r.exit_spot==100 and r.exit_reason=='spot_alert_sl'
        receipt(self.m,r)
        r.lot_size += 1
        with pytest.raises(AssertionError,match='lot_size'):
            receipt(self.m,r)

    def test_historical_audit(self):
        self.m.cfg['cost_regime'] = 'historical'
        r = SimpleNamespace(**execute(self.m,self.s,self.p,self.r).fields)
        receipt(self.m,r)
        for key in ('ipft_inr','exchange_txn_inr','lot_size'):
            with pytest.raises(AssertionError,match=key):
                receipt(self.m,SimpleNamespace(**(vars(r)|{key:getattr(r,key)+1})))

    def test_random_control(self):
        for minute in (29,59):
            t = self.t.replace(hour=10,minute=minute)
            self.m.spot.loc[t-29*MIN:t,'open'] = 120
            original = dict(entry_ts_ist=t,trade_id='x',direction='CE',entry_spot=100,
                            initial_spot_stop=105,alert_high=105,alert_low=99,entry_delta=.3,expiry_date=1)
            self.r.trades = [original]
            self.r.skips.clear()
            calls = []
            def select(s,*args):
                calls.append(s)
                if len(calls)==1:
                    raise Missing('MISSING_OPTION_BAR')
                args[-1].log(s.entry,'PARTIAL_GREEKS_NA','unavailable delta','warning')
                return 1,None,None,SimpleNamespace(delta=.3),None
            self.m.select = select
            with patch('backtest.run_all.execute',return_value=SimpleNamespace(fields={'trade_id':'y'})):
                benchmark(self.m,self.r,self.p,42,max_attempts=2)
            assert len(calls)==2 and all(s.entry<t and s.stop==125 for s in calls)
            assert self.r.trades[-1]['matched_id']=='x'
            assert [w.reason for w in self.r.skips]==['PARTIAL_GREEKS_NA']

    def test_random_exhaustion(self):
        r = execute(self.m,replace(self.s,stop=10200),self.p,self.r).fields
        self.r.trades = [r]
        with patch.object(self.m,'select',side_effect=Missing('MISSING_OPTION_BAR')):
            benchmark(self.m,self.r,self.p,42,max_attempts=29)
        assert [e.reason for e in self.r.skips]==['NO_RANDOM_MATCH']
        assert 'MISSING_OPTION_BAR=' in self.r.skips[0].detail

    def test_sparse_orb(self):
        self.m.spot = self.m.spot.iloc[15:375]
        assert not list(orb_option_sell.signals(self.m,dict(timeframe='15m'),self.r))
        assert self.r.skips[0].reason=='MISSING_OPENING_RANGE'

    def test_lazy_contract_equivalence(self):
        m = self.m
        e = min(m.files)
        expected = execute(m,self.s,self.p,self.r).fields
        assert option_dates(self.db,[m.files[e]],m.cfg)==set(m.spot.index.date)
        m.clear()
        m.chain = lambda expiry:(self.db.read_parquet(str(m.files[expiry]),hive_partitioning=False),None)
        with patch.object(m,'subset',wraps=m.subset) as subset:
            assert execute(m,self.s,self.p,self.r).fields==expected
            lookup = m.select(self.s,self.p,m.spot.at[self.t,'open'])[-1]
            assert lookup.index.is_monotonic_increasing
            assert sum(call.args[1]=='timestamp' for call in subset.call_args_list)==1
        assert m.subset(e,'timestamp',self.t-MIN*200).empty

    def test_iv_rejects_zero(self):
        from backtest.strategies import iv_regime_mr
        t = self.m.spot.index[760]
        event = replace(self.s,trigger=t,entry=t)
        quotes = pd.DataFrame(dict(strike=10000,iv=[.1,.2,0.]),
                              index=self.m.spot.index[[9,384,759]])
        self.m.chain = lambda _: (quotes,None)
        with patch('backtest.strategies.iv_regime_mr.ema5_bb.signals',return_value=[event]):
            assert not list(iv_regime_mr.signals(
                self.m,dict(coverage=1,lookback=2,percentile=25),self.r))
        assert self.r.skips[-1].reason=='MISSING_IV'

    def test_entry_lot_takes_precedence(self):
        e,d,k,q,lookup = self.m.select(self.s,self.p,self.m.spot.at[self.t,'open'])
        lookup = lookup.copy()
        lookup['lot_size'] = 75
        lookup.loc[(self.t,self.s.side,k),'lot_size'] = 25
        self.m.select = lambda *_:(e,d,k,q,lookup)
        with pytest.raises(Missing) as err:
            execute(self.m,self.s,self.p,self.r)
        assert err.value.code=='LOT_SIZE_MISMATCH'

    def test_holiday_earnings_window(self):
        import numpy as np
        self.m.calendar = np.busdaycalendar(holidays=['2025-08-22'])
        calendar = pd.DataFrame(dict(symbol=['NIFTY50'],date=['2025-08-25']))
        with patch('pandas.read_csv',return_value=calendar),patch.object(
                stock_extreme_fade,'gaps',return_value=[self.s]):
            assert not list(stock_extreme_fade.signals(self.m,dict(earnings=True,gap=.02),self.r))
        assert self.r.skips[-1].reason=='EARNINGS_BLACKOUT'

    def test_lazy_iv_one_pass(self):
        from backtest.strategies import iv_regime_mr
        m = self.m
        e = min(m.files)
        expected = iv_regime_mr.atm_iv(m,e)
        m.clear()
        m.files = {e:m.files[e],date(2026,1,1):None}
        relation = self.db.read_parquet(str(m.files[e]),hive_partitioning=False)
        events = [replace(self.s,entry=m.spot.index[i]) for i in (760,761)]
        with patch.object(m,'chain',return_value=(relation,None)) as chain, patch.object(
                iv_regime_mr.ema5_bb,'signals',return_value=events):
            for _ in range(2):
                list(iv_regime_mr.signals(m,dict(coverage=1,lookback=2,percentile=60),self.r))
            actual = iv_regime_mr.atm_iv(m,e)
            pd.testing.assert_series_equal(actual.sort_index(),expected.sort_index(),check_freq=False)
            m.features['atm_iv',e] = actual.drop(m.spot.index[9])
            list(iv_regime_mr.signals(m,dict(coverage=1,lookback=2,percentile=60),self.r))
            chain.assert_called_once_with(e)
            assert self.r.skips[-1].reason=='MISSING_IV'

    def test_configured_session_gap(self):
        import numpy as np
        m = self.m
        t = m.spot.index[374]
        absent = m.spot.index[375].date()
        m.spot = m.spot.drop(m.spot.index[375:750])
        s = replace(self.s,trigger=t,entry=t)
        p = self.p|dict(intraday=False)
        m.cfg['holidays'] = ['2025-01-01']
        m.calendar = np.busdaycalendar(holidays=m.cfg['holidays'])
        with pytest.raises(Missing,match='missing_minutes=375'):
            execute(m,s,p,self.r,'spot')
        m.calendar = np.busdaycalendar(holidays=[absent])
        assert execute(m,s,p,self.r,'spot').fields['exit_ts_ist']==m.spot.index[379]

    def test_midpoint_sizing(self):
        p = self.p|dict(timeframe='15m',stop='midpoint',max_trades=1)
        s = next(orb_option_sell.signals(self.m,p,self.r))
        distance = abs(self.m.spot.at[s.entry,'open']-s.stop)
        with patch('backtest.options_engine.size',return_value=1) as size:
            execute(self.m,s,p,self.r,'spot')
        assert size.call_args.args[2]==distance

    def test_earnings_calendar_location(self):
        reference = self.root/'reference'
        reference.mkdir(exist_ok=True)
        (reference/'earnings_calendar.csv').write_text(f'symbol,date\nDEMO,{self.t.date()}\n')
        self.m.symbol = 'DEMO'
        params = dict(earnings=True, gap=.02)
        with patch.object(stock_extreme_fade, 'gaps', return_value=[self.s]):
            self.m.path = self.root/'data'/'stocks'/'DEMO'
            assert not list(stock_extreme_fade.signals(self.m, params, self.r))
            self.m.path = self.root/'synthetic'/'stocks'/'DEMO'
            assert list(stock_extreme_fade.signals(self.m, params, self.r)) == [self.s]
