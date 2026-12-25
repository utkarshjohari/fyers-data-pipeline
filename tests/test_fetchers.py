from contextlib import closing
from datetime import date
from unittest.mock import Mock, patch

import pandas as pd
import pyarrow.parquet as pq
import pytest

# Import the scripts without loading local credentials.
with patch('dotenv.load_dotenv'):
    from src import config, fetch_options, fetch_spot


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'STATE_DIR', tmp_path)
    monkeypatch.setattr(config, 'CHECKPOINT_DB', tmp_path/'test.sqlite')
    monkeypatch.setattr(config, 'MISSING_CSV', tmp_path/'missing.csv')
    monkeypatch.setattr(config, 'MAX_REQ_PER_SEC', 1000000)
    return tmp_path


def test_active_spot_chunk(state, monkeypatch, caplog):
    monkeypatch.setattr(fetch_spot, 'today_ist', lambda: date(2025, 8, 22))
    chunks = [('2025-08-20','2025-08-21'), ('2025-08-22','2025-08-22')]
    monkeypatch.setattr(fetch_spot, 'get_chunks', lambda *_: chunks)
    api = Mock()
    api.history.side_effect = [
        dict(s='no_data'), dict(s='no_data'),
        dict(s='ok', candles=[[100,1,1,1,1,2]]),
        dict(s='ok', candles=[[100,1,1,1,1,3],[160,1,1,1,1,4]]),
    ]
    with closing(fetch_spot.init_db()) as db:
        for _ in range(3):
            fetch_spot.fetch_symbol(api,db,'test','symbol',state)
        assert db.execute('SELECT range_from,range_to FROM spot_chunks').fetchall()==chunks[:1]
    assert api.history.call_count==4
    assert pd.read_parquet(state/'spot_1m.parquet').volume.tolist()==[3,4]
    assert 'Conflicting duplicate' in caplog.text


def test_api_guards(monkeypatch):
    monkeypatch.setattr(config,'CLIENT_ID','')
    with pytest.raises(RuntimeError,match='CLIENT_ID'):
        fetch_spot.main()
    for bad in (None, [], 'unexpected'):
        with pytest.raises(RuntimeError,match='response type'):
            fetch_spot.paced_call(lambda _: bad,{},0)
        for node in (bad,dict(expiry_dates=bad),dict(expiry_dates=dict(options=bad))):
            api = Mock()
            api.expiry_dates.return_value = dict(s='ok',data=node)
            assert fetch_options.fetch_expiry_dates(api,'test',0,0)==[]


def test_option_layout(tmp_path, caplog):
    path = tmp_path/'expiry.parquet'
    frame = pd.DataFrame(dict(timestamp=range(9000),symbol='A',strike=100,option_type='PE',iv=.2))
    other = frame.iloc[:2].assign(symbol='B',option_type='CE')
    fetch_options.save_expiry([frame.iloc[::-1],other,other.assign(iv=.3)],path)
    assert 'Conflicting duplicate' in caplog.text
    assert pq.ParquetFile(path).num_row_groups==2
    saved = pd.read_parquet(path)
    assert saved.iloc[0].option_type=='CE' and saved.iloc[0].iv==.3
    assert saved.iloc[2:].timestamp.is_monotonic_increasing


def test_monthly_overlap_and_checkpoint_upgrade(state, monkeypatch):
    dates = ['2025-08-14','2025-08-21','2025-08-28']
    monkeypatch.setattr(fetch_options,'fetch_expiry_dates',lambda *_:dates)
    pd.DataFrame(dict(timestamp=pd.to_datetime(dates),close=100)).to_parquet(state/'spot_1m.parquet')
    api = Mock()
    api.history_underlying_symbols.return_value = dict(s='ok',data=dict(contracts=dict(options=['X25AUG100CE'])))
    calls = []
    def fetch(api,symbol,strike,side,start,end,interval):
        calls.append((start,end))
        return pd.DataFrame(dict(timestamp=[pd.Timestamp(end)],symbol=symbol,strike=strike,option_type=side))
    monkeypatch.setattr(fetch_options,'fetch_contract_1m',fetch)
    with closing(fetch_options.init_db()) as db:
        args = (api,db,'NIFTY50','X',state)
        assert fetch_options.run_bucket(*args,monthly_lookback_days=0)==3
        assert calls[-2:]==[('2025-08-05',dates[1]),('2025-08-12',dates[2])]
        db.execute('UPDATE option_expiries SET window_start=NULL')
        assert fetch_options.run_bucket(*args)==1
        assert calls[-1]==('2025-07-14',dates[2])
        assert fetch_options.run_bucket(*args)==0


def test_expanded_retry(state, monkeypatch):
    monkeypatch.setattr(config,'MISSING_CSV',state/'missing.csv')
    dates = ['2025-08-28']
    monkeypatch.setattr(fetch_options,'fetch_expiry_dates',lambda *_:dates)
    pd.DataFrame(dict(timestamp=pd.bdate_range('2025-07-14',dates[0]),close=100)).to_parquet(state/'spot_1m.parquet')
    api = Mock()
    symbols = ['X25AUG100CE','X25AUG100PE']
    api.history_underlying_symbols.return_value = dict(s='ok',data=dict(contracts=dict(options=symbols)))
    calls = []
    def fetch(api,symbol,strike,side,start,end,interval):
        calls.append(symbol)
        if len(calls) == 4:
            raise fetch_options.ContractAPIError('test')
        return pd.DataFrame(dict(timestamp=[pd.Timestamp(end)],symbol=symbol,strike=strike,option_type=side))
    monkeypatch.setattr(fetch_options,'fetch_contract_1m',fetch)
    with closing(fetch_options.init_db()) as db:
        for days in [0,45,45]:
            fetch_options.run_bucket(api,db,'NIFTY50','X',state,monthly_lookback_days=days)
    assert calls == symbols*2 + [symbols[1]]
