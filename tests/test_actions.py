import pandas as pd
import pytest
from src.actions import load_actions, traded, parity, intrinsic


def test_conversion_and_policy(tmp_path):
    path = tmp_path/'actions.csv'
    header = 'symbol,ex_date,type,price_factor,strike_policy\n'
    path.write_text(header+'TEST,2024-10-28,bonus,2,adjusted_by_exchange\n')
    actions = load_actions(path)
    args = (actions,'TEST','2024-10-01')
    assert traded(*args,'2024-10-24',1250) == 2500
    assert traded(*args,'2024-10-31',1250) == 1250
    assert intrinsic(*args,'2024-10-24',1250,2400,'CE') == 100
    path.write_text(header+'TEST,2024-10-28,bonus,2,unadjusted\n')
    assert traded(load_actions(path),'TEST','2024-10-01','2024-10-31',1250) == 2500
    path.write_text(header+'TEST,2024-10-28,bonus,0,unknown\n')
    with pytest.raises(ValueError):
        load_actions(path)


def test_liquid_parity():
    t = pd.Timestamp('2024-10-01')
    bars = pd.DataFrame(dict(strike=[2500,2500,1200,1200], option_type=['CE','PE']*2,
                             close=[10,11,8,8],volume=[10,10,0,10]),index=[t]*4)
    assert parity(bars,2500,.05) is None
    assert parity(bars,1250,.05) == 'CORP_ACTION_MISMATCH'
    bars.index = [t,t+pd.Timedelta(minutes=1),t,t]
    assert parity(bars,1250,.05) == 'PARITY_CHECK_UNAVAILABLE'


def test_download_selection_and_demerger():
    from tests.test_fetchers import fetch_options
    from backtest.strategies.stock_extreme_fade import gaps
    from types import SimpleNamespace
    from unittest.mock import Mock
    actions = {'TEST': {'2024-10-28': ('bonus',2,'adjusted_by_exchange')}}
    frame = pd.DataFrame(dict(timestamp=pd.to_datetime(['2024-10-01']),close=[1250]))
    assert fetch_options.select_atm_contracts(
        frame,['X24OCT1250CE','X24OCT2500CE'],0,name='TEST',expiry='2024-10-24',
        actions=actions)[0][1] == 2500
    frame = pd.DataFrame(dict(open=[100,50],close=[100,50]),
                         index=pd.to_datetime(['2024-10-25 15:29','2024-10-28 09:15']))
    result = Mock(busy=None)
    market = SimpleNamespace(spot=frame,demergers=['2024-10-28'])
    assert not list(gaps(market,dict(gap=.05),result))
    assert result.log.call_args.args[1] == 'DEMERGER_GAP_SUPPRESSED'
