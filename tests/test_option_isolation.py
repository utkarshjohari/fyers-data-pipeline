from contextlib import closing
from unittest.mock import Mock
import pandas as pd
import pytest
from tests.test_fetchers import config, fetch_options as fo, state
from src.fetch_common import Fatal


@pytest.fixture
def cli(state,monkeypatch):
    api = Mock()
    for key in ('CLIENT_ID','ACCESS_TOKEN','FYERS_PLAN'):
        monkeypatch.setattr(config,key,'prime')
    monkeypatch.setattr('sys.argv',['fetch_options'])
    monkeypatch.setattr(fo,'BUCKETS',{'A':('A',state/'A'),'B':('B',state/'B')})
    monkeypatch.setattr(fo.fyersModel,'FyersModel',Mock())
    monkeypatch.setattr(fo,'MarketClient',lambda *_:api)
    for name in ('A','B'):
        (state/name).mkdir()
        pd.DataFrame(dict(timestamp=pd.bdate_range('2025-06-01','2025-08-28'),close=100)).to_parquet(
            state/name/'spot_1m.parquet')
    api.history_underlying_symbols.return_value = contracts('X25AUG100CE','X25AUG100PE')
    monkeypatch.setattr(fo,'fetch_expiry_dates',Mock(return_value=['2025-08-28']))
    def fetch(api,symbol,strike,side,start,end):
        return pd.DataFrame(dict(timestamp=pd.bdate_range(end=end,periods=15),symbol=symbol,
                                 strike=strike,option_type=side,close=10,volume=2))
    monkeypatch.setattr(fo,'fetch_contract_1m',fetch)
    return api


def contracts(*symbols):
    return dict(s='ok',data=dict(contracts=dict(options=list(symbols))))


@pytest.mark.parametrize('failure',['ZERO_EXPIRIES','EXPIRY_DISCOVERY_ERROR','INVALID_CONTRACT_SYMBOL'])
def test_isolation(cli,state,capsys,failure):
    if failure=='INVALID_CONTRACT_SYMBOL':
        good = cli.history_underlying_symbols.return_value
        cli.history_underlying_symbols.side_effect = [contracts('bad'),good,good]
        fo.fetch_expiry_dates.side_effect = [['2025-07-31','2025-08-28'],['2025-08-28']]
    else:
        fo.fetch_expiry_dates.side_effect = [RuntimeError(failure),['2025-08-28']]
    with pytest.raises(SystemExit) as err:
        fo.main()
    assert err.value.code != 0
    out = capsys.readouterr().out
    assert all(x in out for x in ('FAILED_BUCKETS','FAILED_EXPIRIES',failure))
    with closing(fo.init_db()) as db:
        assert db.execute("SELECT status FROM option_expiries WHERE underlying='B'").fetchone()==('complete',)
        if failure=='INVALID_CONTRACT_SYMBOL':
            assert db.execute("SELECT status FROM option_expiries WHERE underlying='A' ORDER BY expiry_date").fetchall()==[('error',),('complete',)]


def test_fatal_resume(cli,state,monkeypatch):
    fetch = fo.fetch_contract_1m
    def interrupted(*args):
        if args[3]=='PE':
            raise Fatal('rate limit')
        return fetch(*args)
    monkeypatch.setattr(fo,'fetch_contract_1m',interrupted)
    with pytest.raises(Fatal):
        fo.main()
    assert fo.fetch_expiry_dates.call_count==1
    with closing(fo.init_db()) as db:
        assert db.execute('SELECT status,contracts_fetched FROM option_expiries').fetchall()==[('partial',1)]
        assert db.execute('SELECT symbol FROM contract_windows').fetchall()==[('X25AUG100CE',)]
        assert len(pd.read_parquet(state/'A/options/expiry=2025-08-28.parquet'))==15
        retry = Mock(side_effect=fetch)
        monkeypatch.setattr(fo,'fetch_contract_1m',retry)
        fo.run_bucket(cli,db,'A','A',state/'A')
        assert retry.call_count==1 and retry.call_args.args[3]=='PE'
