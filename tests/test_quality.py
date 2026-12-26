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


def test_quality(tmp_path):
    from backtest.data_quality import report
    folder = tmp_path/'NIFTY50'
    (folder/'options').mkdir(parents=True)
    dates = pd.to_datetime(['2025-08-25 09:15','2025-08-28 09:15']).tz_localize('Asia/Kolkata')
    pd.DataFrame(dict(timestamp=dates,close=100)).to_parquet(folder/'spot_1m.parquet')
    bars = pd.DataFrame(dict(timestamp=[dates[0]]*2,symbol='X',option_type='CE',strike=100,
                            open=1,high=1,low=0,close=1,volume=[75,76]))
    bars.to_parquet(folder/'options/expiry=2025-08-28.parquet')
    report(folder,tmp_path/'out',load(),{})
    df = pd.read_csv(tmp_path/'out/NIFTY50_2025-08-28.csv')
    assert df.minutes.sum()==1 and df.duplicates.sum()==1 and df.zero_prices.sum()==2
    assert df.non_divisible.sum()==1 and '2025-08-26' in set(df.day)


def test_quality_history_floor(tmp_path,capsys):
    from backtest.data_quality import report
    folder = tmp_path/'NIFTY50'
    (folder/'options').mkdir(parents=True)
    dates = pd.to_datetime(['2021-12-31 09:15','2022-01-03 09:15']).tz_localize('Asia/Kolkata')
    pd.DataFrame(dict(timestamp=dates[1:],close=100)).to_parquet(folder/'spot_1m.parquet')
    bars = pd.DataFrame(dict(timestamp=dates,symbol='X',option_type='CE',strike=100,
                            open=1,high=1,low=1,close=1,volume=1))
    bars.to_parquet(folder/'options/expiry=2022-01-27.parquet')
    out = tmp_path/'out'
    report(folder,out,load(),{}, {'2022-01-27':'2021-12-13'})
    summary = pd.read_csv(out/'NIFTY50_summary.csv').iloc[0]
    assert summary.start=='2022-01-01'
    assert '2021' not in summary.missing_spot_days
    assert '2022-01-04' in summary.missing_spot_days
    assert pd.read_csv(out/'NIFTY50_2022-01-27.csv').day.min()=='2022-01-03'
    assert 'BEFORE_MIN_HISTORY_DATE' in capsys.readouterr().out


def test_quality_delta_alias(tmp_path):
    from backtest.data_quality import report

    folder = tmp_path/'NIFTY50'
    (folder/'options').mkdir(parents=True)
    t = pd.Timestamp('2025-08-28 09:15', tz='Asia/Kolkata')
    pd.DataFrame(dict(timestamp=[t], close=100)).to_parquet(folder/'spot_1m.parquet')
    bars = pd.DataFrame(dict(timestamp=[t], symbol='X', option_type='CE', strike=100,
                             open=1, high=1, low=1, close=1, volume=75, Delta=.30))
    bars.to_parquet(folder/'options/expiry=2025-08-28.parquet')
    report(folder, tmp_path/'out', load(), {})
    summary = pd.read_csv(tmp_path/'out/NIFTY50_summary.csv')
    assert summary.at[0, 'delta0.30'] == .5
