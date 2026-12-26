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
    monkeypatch.setattr(config, 'REFERENCE_DIR', tmp_path)
    monkeypatch.setattr(config, 'MISSING_CSV', tmp_path/'missing.csv')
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
            fetch_spot.paced_call(lambda _: bad,{})
        for node in (bad,dict(expiry_dates=bad),dict(expiry_dates=dict(options=bad))):
            api = Mock()
            api.expiry_dates.return_value = dict(s='ok',data=node)
            with pytest.raises(RuntimeError, match='EXPIR'):
                fetch_options.fetch_expiry_dates(api,'test',0)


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
    pd.DataFrame(dict(timestamp=pd.bdate_range('2025-07-14',dates[-1]),close=100)).to_parquet(state/'spot_1m.parquet')
    api = Mock()
    api.history_underlying_symbols.return_value = dict(s='ok',data=dict(contracts=dict(options=['X25AUG100CE'])))
    calls = []
    def fetch(api,symbol,strike,side,start,end):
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
    def fetch(api,symbol,strike,side,start,end):
        calls.append(symbol)
        if len(calls) == 4:
            raise fetch_options.ContractAPIError('test')
        return pd.DataFrame(dict(timestamp=[pd.Timestamp(end)],symbol=symbol,strike=strike,option_type=side))
    monkeypatch.setattr(fetch_options,'fetch_contract_1m',fetch)
    with closing(fetch_options.init_db()) as db:
        for days in [0,45,45]:
            fetch_options.run_bucket(api,db,'NIFTY50','X',state,monthly_lookback_days=days)
    assert calls == symbols*2 + [symbols[1]]


def test_refetch_absent(state, monkeypatch):
    monkeypatch.setattr(fetch_spot,'get_chunks',lambda *_:[('2024-01-01','2024-01-02')])
    api = Mock()
    api.history.return_value = dict(s='ok',candles=[])
    with closing(fetch_spot.init_db()) as db:
        db.execute("INSERT INTO spot_chunks VALUES ('X','2024-01-01','2024-01-02',1)")
        fetch_spot.fetch_symbol(api,db,'X','X',state)
        assert api.history.call_count == 1
        assert db.execute('SELECT rows FROM spot_chunks').fetchone() == (0,)


def test_partial_spot(state, monkeypatch):
    dates = ['2025-08-14','2025-08-21','2025-08-28']
    monkeypatch.setattr(fetch_options,'fetch_expiry_dates',lambda *_:dates)
    pd.DataFrame(dict(timestamp=pd.to_datetime(dates),close=100)).to_parquet(state/'spot_1m.parquet')
    api = Mock()
    api.history_underlying_symbols.return_value = dict(s='ok',data=dict(contracts=dict(options=['X25AUG100CE'])))
    api.fno_historical_data.return_value = dict(s='no_data')
    with closing(fetch_options.init_db()) as db:
        assert fetch_options.run_bucket(api,db,'TEST','X',state,from_date=dates[1],to_date=dates[1]) == 1
        assert db.execute('SELECT status,no_data_contracts FROM option_expiries').fetchone()==('partial_spot',1)
    assert pd.read_csv(state/'expiries_TEST.csv').expiry.tolist() == dates


def test_failure_summary(state, monkeypatch, capsys):
    monkeypatch.setattr(config,'CLIENT_ID','test')
    monkeypatch.setattr(config,'ACCESS_TOKEN','test')
    monkeypatch.setattr(config,'FYERS_PLAN','prime')
    monkeypatch.setattr(fetch_spot,'SYMBOLS',{'A':('A',state),'B':('B',state)})
    monkeypatch.setattr(fetch_spot,'get_chunks',lambda *_:[('2024-01-01','2024-01-02')])
    monkeypatch.setattr('sys.argv',['fetch_spot'])
    with patch.object(fetch_spot.fyersModel,'FyersModel') as model:
        model.return_value.history.side_effect = [dict(s='error',code=-99),dict(s='ok',candles=[])]
        with pytest.raises(SystemExit) as err:
            fetch_spot.main()
        assert err.value.code != 0 and model.return_value.history.call_count == 2
        assert 'FAILED_SYMBOLS' in capsys.readouterr().out


def test_legacy_partial_migration(state):
    import sqlite3
    with closing(sqlite3.connect(config.CHECKPOINT_DB)) as db, db:
        db.execute("""CREATE TABLE option_expiries(underlying TEXT, expiry_date TEXT,
            contracts_fetched INTEGER, rows INTEGER, status TEXT CHECK(status='complete'),
            window_start TEXT, PRIMARY KEY(underlying,expiry_date))""")
        db.execute("INSERT INTO option_expiries VALUES ('X','2025-01-30',1,42,'complete','2025-01-01')")
    with closing(fetch_options.init_db()) as db:
        assert db.execute('SELECT rows,status,window_start,no_data_contracts FROM option_expiries').fetchone() == (
            42,'partial_error','2025-01-01',None)
        db.execute("UPDATE option_expiries SET status='partial_spot'")


def test_discovery_cannot_publish_partial_list():
    api = Mock()
    api.expiry_dates.side_effect = [
        dict(s='ok',data=dict(expiry_dates=dict(options=['2025-01-30']))),
        dict(s='ok',data={})]
    with pytest.raises(RuntimeError,match='EXPIR'):
        fetch_options.fetch_expiry_dates(api,'X',1)


def test_columns_required():
    api = Mock()
    api.fno_historical_data.return_value = dict(s='ok',candles=[[1]*12])
    with pytest.raises(fetch_options.ContractAPIError,match='INVALID_CANDLE_COLUMNS'):
        fetch_options.fetch_contract_1m(api,'X',100,'CE','2025-01-01','2025-01-02')


@pytest.mark.parametrize('bad,n,status',[(1,20,'complete'),(16,20,'parity_failed'),(5,5,'parity_unavailable')])
def test_expiry_parity(state, monkeypatch, bad, n, status):
    from backtest.data_quality import report
    from backtest.config_loader import load
    folder = state/'NIFTY50'
    folder.mkdir()
    days = pd.bdate_range('2025-07-01','2025-08-28',tz='Asia/Kolkata')
    times = pd.date_range(days[-1]+pd.Timedelta('9h15m'),periods=n,freq='min')
    pd.DataFrame(dict(timestamp=days.append(times),close=100)).to_parquet(folder/'spot_1m.parquet')
    monkeypatch.setattr(fetch_options,'fetch_expiry_dates',lambda *_:['2025-08-28','2025-09-04'])
    api = Mock()
    api.history_underlying_symbols.return_value = dict(s='ok',data=dict(contracts=dict(
        options=['X25AUG100CE','X25AUG100PE'])))
    def fetch(api,symbol,strike,side,start,end):
        return pd.DataFrame(dict(timestamp=times,symbol=symbol,strike=strike,option_type=side,
            open=10,low=10,high=60,close=[60 if side=='CE' and i<bad else 10 for i in range(n)],volume=10))
    monkeypatch.setattr(fetch_options,'fetch_contract_1m',fetch)
    with closing(fetch_options.init_db()) as db:
        assert fetch_options.run_bucket(api,db,'NIFTY50','X',folder)==2
        assert db.execute("SELECT status,rows FROM option_expiries WHERE expiry_date='2025-08-28'").fetchone()==(status,2*n)
        assert db.execute('SELECT count(*) FROM contract_windows').fetchone()==(4,)
    assert report(folder,state/'out',load(),{}) == (status=='parity_failed')


def test_range_guard(state,monkeypatch):
    monkeypatch.setattr(fetch_options,'fetch_expiry_dates',lambda *_:['2025-08-28'])
    pd.DataFrame(dict(timestamp=pd.bdate_range('2025-07-01','2025-08-28'),close=50)).to_parquet(state/'spot_1m.parquet')
    api = Mock()
    api.history_underlying_symbols.return_value = dict(s='ok',data=dict(contracts=dict(options=['X25AUG100CE'])))
    api.fno_historical_data.return_value = dict(s='no_data')
    with closing(fetch_options.init_db()) as db:
        args = (api,db,'TEST','X',state)
        fetch_options.run_bucket(*args)
        assert db.execute('SELECT status FROM option_expiries').fetchone()==('parity_failed',)
        assert not api.fno_historical_data.called
        assert fetch_options.run_bucket(*args)==0
        fetch_options.run_bucket(*args,allow_parity_fetch=True)
        assert api.fno_historical_data.call_count==1


def test_engine_failed_checkpoint(state):
    from backtest.options_engine import Market
    from backtest.config_loader import load
    from backtest.data_loader import session
    from backtest.synthetic import generate
    from backtest.schema_adapter import Missing
    generate(state/'data',days=1,symbols=('NIFTY50',))
    with closing(fetch_options.init_db()) as db, db:
        db.execute("""INSERT INTO option_expiries(underlying,expiry_date,status)
                      VALUES ('NSE:NIFTY50-INDEX','2025-08-28','parity_failed')""")
    cfg = load()
    cfg['checkpoint_db'] = config.CHECKPOINT_DB
    cfg['duckdb']['temp_directory'] = str(state/'spill')
    with session(cfg) as db:
        m = Market(db,state/'data/NIFTY50',cfg)
        with pytest.raises(Missing,match='PARITY_FAILED_EXPIRY'):
            m.chain(min(m.files))


def test_january_history_floor(state,monkeypatch,capsys):
    expiry = '2022-01-27'
    monkeypatch.setattr(fetch_options,'fetch_expiry_dates',lambda *_:['2021-12-30',expiry])
    days = pd.bdate_range('2022-01-01',expiry,tz='Asia/Kolkata')
    times = days[days.day!=26] + pd.Timedelta('9h15m')
    pd.DataFrame(dict(timestamp=times,close=100)).to_parquet(state/'spot_1m.parquet')
    api = Mock()
    api.history_underlying_symbols.return_value = dict(s='ok',data=dict(
        contracts=dict(options=['X22JAN100CE','X22JAN100PE'])))
    starts = []
    def fetch(api,symbol,strike,side,start,end):
        starts.append(start)
        return pd.DataFrame(dict(timestamp=times,symbol=symbol,strike=strike,
                                 option_type=side,close=10,volume=1))
    monkeypatch.setattr(fetch_options,'fetch_contract_1m',fetch)
    with closing(fetch_options.init_db()) as db:
        args = (api,db,'NIFTY50','X',state)
        fetch_options.run_bucket(*args)
        assert starts == ['2022-01-01']*2
        assert db.execute('SELECT expiry_date,window_start,status FROM option_expiries').fetchall()==[
            (expiry,'2022-01-01','complete')]
        assert fetch_options.run_bucket(*args)==0
    assert 'BEFORE_MIN_HISTORY_DATE' in capsys.readouterr().out
    assert pd.read_csv(state/'expiries_NIFTY50.csv').expiry.tolist()==['2021-12-30',expiry]


def test_empty_option_candles():
    api = Mock()
    api.fno_historical_data.side_effect = [
        dict(s='ok', candles=[]), dict(s='ok', candles=None), dict(s='ok')]
    args = (api, 'X', 100, 'CE', '2024-10-01', '2024-10-31')
    assert fetch_options.fetch_contract_1m(*args).empty
    for _ in range(2):
        with pytest.raises(fetch_options.ContractAPIError):
            fetch_options.fetch_contract_1m(*args)


def test_engine_checkpoint_eligibility(state):
    from backtest.config_loader import load
    from backtest.data_loader import session
    from backtest.options_engine import Market
    from backtest.schema_adapter import Missing
    from backtest.synthetic import generate

    generate(state/'data', days=1, symbols=('NIFTY50',))
    cfg = load()
    cfg['checkpoint_db'] = config.CHECKPOINT_DB
    cfg['duckdb']['temp_directory'] = str(state/'spill')
    with closing(fetch_options.init_db()) as db, session(cfg) as reader:
        for status in ('partial', 'partial_error', 'error', 'partial_spot',
                       'no_data_only', 'complete', 'parity_unavailable'):
            with db:
                db.execute("""INSERT OR REPLACE INTO option_expiries(underlying,expiry_date,status)
                              VALUES ('NSE:NIFTY50-INDEX','2025-08-28',?)""", (status,))
            market = Market(reader, state/'data/NIFTY50', cfg)
            expiry = min(market.files)
            if status in ('complete', 'parity_unavailable'):
                market.chain(expiry)
            else:
                with pytest.raises(Missing, match=f'INCOMPLETE_EXPIRY .* {status}$'):
                    market.chain(expiry)
