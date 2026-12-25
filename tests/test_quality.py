import pandas as pd
from backtest.config_loader import load
from backtest.data_quality import coverage
from src.actions import width


def test_width_and_hits():
    cfg = load()
    assert [width(cfg,s) for s in ('NIFTY50','BANKNIFTY','TEST')] == [20,20,12]
    t = pd.Timestamp('2025-08-20')
    rows = pd.DataFrame(dict(timestamp=[t,t],strike=[100,250],delta=[.5,.16],
                             option_type='CE',volume=1,close=1))
    hits = coverage(rows,pd.Series([100],index=[t]),50,20,['steps3','delta0.15','delta0.30'])
    assert hits == {'steps3':.5,'delta0.15':.5,'delta0.30':0}
