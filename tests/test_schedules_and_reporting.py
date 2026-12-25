from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from backtest.config_loader import load
from backtest.costs_and_lots import charges,lot
from backtest.metrics import plateau
from backtest.options_engine import execute
from backtest.reporting import finish,report
from backtest.run_all import spot_gaps
from backtest.strategies.base import SkipRecord
from tests.conftest import Fixture


@pytest.mark.parametrize('expiry,monthly,expected',[
    ('2024-04-25',True,50), ('2024-05-02',False,25),
    ('2024-12-19',False,25), ('2025-01-02',False,75),
    ('2025-01-30',True,25), ('2025-02-27',True,75),
    ('2025-12-23',False,75), ('2025-12-30',True,75),
    ('2026-01-06',False,65), ('2026-01-27',True,65)])
def test_nifty(expiry,monthly,expected):
    assert lot(load(),'NIFTY50',expiry,is_monthly=monthly)==expected


@pytest.mark.parametrize('expiry,expected',[
    ('2023-07-26',25), ('2023-07-27',15), ('2024-12-26',15),
    ('2025-01-29',15), ('2025-02-26',30), ('2025-04-24',30),
    ('2025-05-29',30), ('2025-06-26',30), ('2025-07-31',35),
    ('2025-12-30',35), ('2026-01-27',30)])
def test_bank(expiry,expected):
    assert lot(load(),'BANKNIFTY',expiry,is_monthly=True)==expected


@pytest.mark.parametrize('symbol,expiry,eod,old,new',[
    ('NIFTY50','2025-03-27','2024-12-26',25,75),
    ('BANKNIFTY','2025-03-26','2024-12-24',15,30),
    ('BANKNIFTY','2025-09-25','2025-04-24',30,35),
    ('BANKNIFTY','2025-12-30','2025-04-24',30,35),
    ('NIFTY50','2026-03-31','2025-12-30',75,65),
    ('BANKNIFTY','2026-03-31','2025-12-30',35,30)])
def test_existing_quarterlies(symbol,expiry,eod,old,new):
    c = load()
    assert lot(c,symbol,expiry,True,eod)==old
    assert lot(c,symbol,expiry,True,pd.Timestamp(eod)+pd.Timedelta(days=1))==new


def test_ambiguous():
    for day in ('2024-12-20','2025-01-02','2025-01-30','2025-02-26'):
        with pytest.raises(ValueError,match='Ambiguous'):
            lot(load(),'NIFTY50',day)


@pytest.mark.parametrize('day,options,futures',[
    ('2024-09-30',(4950,50),(188,10)),
    ('2024-10-01',(3503,50),(173,10)),
    ('2026-02-28',(3503,50),(173,10)),
    ('2026-03-01',(3552.99,.01),(182.99,.01))])
def test_charges(day,options,futures):
    c = load()|dict(cost_regime='historical')
    for future,(txn,ipft) in enumerate([options,futures]):
        f = charges(c,6e6,4e6,day,future)
        assert f['exchange_txn_inr']==pytest.approx(txn)
        assert f['ipft_inr']==pytest.approx(ipft)
        taxable = 40+txn+ipft+10
        assert f['gst_inr']==pytest.approx(.18*taxable)
        assert f['total_charges_inr']==pytest.approx(1.18*taxable+f['stt_inr']+f['stamp_duty_inr'])


def test_cross_boundary_and_current():
    c = load()
    assert charges(c,1e7,0,'2024-09-30')['exchange_txn_inr']==pytest.approx(3552.99)
    c['cost_regime'] = 'historical'
    f = charges(c,1e7,1e7,'2026-02-28',buy_day='2026-03-01')
    assert f['exchange_txn_inr']==pytest.approx(3503+3552.99)
    assert f['ipft_inr']==pytest.approx(50.01)


def test_health_and_bounded_report(tmp_path):
    dates = pd.bdate_range('2025-01-01',periods=4,tz='Asia/Kolkata')
    spot = pd.DataFrame(1.,index=dates+pd.Timedelta('09:15:00'),columns=['open','high','low','close'])
    spot.iloc[0,1] = np.nan
    gaps = [g for s in ('A','B') for g in spot_gaps(SimpleNamespace(spot=spot,symbol=s))]
    assert len(gaps)==8 and sum(g['missing_minutes'] for g in gaps)==2994
    records = pd.DataFrame([vars(SkipRecord('TEST','A',i,'ema5_bb','1','x'*300)) for i in range(2000)])
    scores = plateau(pd.DataFrame(dict(timeframe='5m',x=[1,2,3],sharpe=[-2,-1,-3])),{'x':[1,2,3]})
    assert 'PLATEAU' not in set(scores.flag) and 'UNPROFITABLE' in set(scores.flag)
    finish(tmp_path,[],[records],{},scores,dict(description='test',split='2025-01-01'),gaps*3)
    assert len(pd.read_csv(tmp_path/'spot_minute_gaps.csv'))==8
    assert len(pd.read_csv(tmp_path/'skipped_trades.csv'))==2000
    assert (tmp_path/'missing_data_report.md').stat().st_size < 10000
    assert 'No profitable plateau found' in (tmp_path/'summary.md').read_text()


class Report(Fixture):
    def test_universe(self):
        dates = list(pd.bdate_range(end='2025-08-29',periods=1000).date)
        dates += list(pd.bdate_range(start='2025-09-01',periods=250).date)
        r = execute(self.m,self.s,self.p,self.r).fields
        t = pd.Timestamp('2025-09-01 09:20',tz='Asia/Kolkata')
        r.update(entry_ts_ist=t,exit_ts_ist=t+pd.Timedelta(minutes=75),minutes_held=75,
                 is_oos=True,net_pnl_inr=-100,expiry_regime='tuesday')
        configs = {'test':self.p,'idle':self.p}
        c = self.cfg|dict(mode='full',split='2025-08-31')
        coverage = {'options':{'NIFTY50':set(dates)}}
        _,_,scores = report(self.root,'test',pd.DataFrame([r]),[],configs,{},dates,c,coverage)
        assert scores.set_index('config_id').at['test','max_drawdown_inr']==100
        df = pd.read_csv(self.root/'test/splits.csv').set_index('split')
        split = df.loc['expiry_regime']
        assert split.universe_days==250 and split.launched_variants==2
        assert split.sharpe==pytest.approx(-np.sqrt(252/250))
        assert split.exposure_pct==pytest.approx(100*75/(375*250*2))
        assert split.max_drawdown_inr==50
        assert df.loc['direction','universe_days']==1250
        coverage['options']['NIFTY50'] = set(dates[-30:])
        report(self.root,'limited',pd.DataFrame([r]),[],configs,{},dates,c,coverage)
        df = pd.read_csv(self.root/'limited/splits.csv').set_index('split')
        assert df.loc['symbol','universe_days']==31  # covered sessions plus exit
