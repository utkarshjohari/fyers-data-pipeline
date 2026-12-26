from inspect import signature
from unittest.mock import Mock
import pytest
import requests
from fyers_apiv3.fyersModel import FyersModel
from src.fetch_common import MarketClient, Limiter, Fatal, require_plan


def test_history_signature():
    signature(FyersModel.history).bind(None, data={})


@pytest.mark.parametrize('code',[429,-429,-360,-8,-15,-16,-17,401,-352,403])
def test_fatal(code):
    api = Mock()
    api.history.return_value = dict(code=code)
    with pytest.raises(Fatal):
        MarketClient(api,Mock()).history({})
    assert api.history.call_count == 1


@pytest.mark.parametrize('message,attempts',[('bad request',1),('',1),('unknown',1),
    ('Something Went Wrong',4),('Gateway Timeout',4),('unexpected error',4)])
def test_retry(message, attempts, caplog):
    api, limiter = Mock(), Mock()
    api.history.return_value = dict(code=-99,errmsg=message,s='error')
    client = MarketClient(api,limiter,sleep=Mock())
    assert client.history({'token':'SECRET','symbol':'ABC'})['code'] == -99
    assert api.history.call_count == limiter.acquire.call_count == attempts
    assert 'SECRET' not in caplog.text and 'ABC' in caplog.text and '-99' in caplog.text
    with pytest.raises(AttributeError):
        client.place_order({})


def test_session_and_parameter_errors():
    api = Mock()
    session = api.service.session
    send = session.request
    send.side_effect = [requests.Timeout(),Mock(status_code=502),Mock(status_code=200)]
    def history(data):
        try:
            response = session.request('GET','test')
        except requests.Timeout:
            return dict(code=-99)
        return dict(code=-99) if response.status_code==502 else dict(s='ok')
    api.history.side_effect = history
    client = MarketClient(api,Mock(),sleep=Mock())
    assert client.history({})['s']=='ok'
    assert send.call_count == 3 and send.call_args.kwargs['timeout']==30
    api.history.side_effect = None
    api.history.return_value = dict(code=-50,message='bad request')
    assert client.history({})['code']==-50
    api.history.return_value = dict(code=-50,message='Plan limit')
    with pytest.raises(Fatal):
        client.history({})


def test_plan_and_windows(tmp_path):
    for plan in ('', 'unknown', 'standard'):
        with pytest.raises(Fatal):
            require_plan(plan,options=True)
    now = [0.]
    def sleep(delay):
        now[0] += delay
    for _ in range(2):
        limiter = Limiter(tmp_path/'rate.sqlite','standard',.9,lambda: now[0],sleep)
        for _ in range(23):
            limiter.acquire()
    assert now[0] >= 60


@pytest.mark.parametrize('status',[401,403,429])
def test_http_abort_even_with_transient_json(status):
    api = Mock()
    session = api.service.session
    session.request.return_value.status_code = status
    def history(data):
        session.request('GET','test')
        return dict(code=-99,message='something went wrong')
    api.history.side_effect = history
    with pytest.raises(Fatal):
        MarketClient(api,Mock()).history({})
    assert api.history.call_count == 1


def test_nested_standard_quota():
    api = Mock()
    api.fno_historical_data.return_value = {
        'code':-50,'s':'error','message':'Invalid input',
        'data':{'resolution':"You've reached the Standard plan limit of 10 requests/day for expired F&O intraday data. For higher API limits, take a FYERS Prime subscription through FYERS Web or App → Profile → FYERS Prime, or visit FYERS - Web . "}}
    with pytest.raises(Fatal):
        MarketClient(api,Mock()).fno_historical_data({})
    assert api.fno_historical_data.call_count == 1


def test_nested_validation_and_retry_scope():
    api = Mock()
    client = MarketClient(api,Mock(),sleep=Mock())
    api.history.return_value = dict(s='error',code=-50,message='Invalid input',data={'limit':'positive integer required'})
    assert client.history({})['code']==-50
    api.history.return_value = dict(s='error',code=-99,message='bad request',data=['timeout'])
    assert client.history({})['code']==-99
    assert api.history.call_count==2
    api.history.return_value = dict(s='error',code=-50,data=[{'details':['STANDARD PLAN LIMIT']}])
    with pytest.raises(Fatal):
        client.history({})


@pytest.mark.parametrize('message', [
    'invalid explanation', 'bad delimiter', 'unlimited', 'date range limit',
    'Date range limit exceeded', 'date-range limit exceeded'])
def test_parameter_limit_words(message):
    api = Mock()
    client = MarketClient(api, Mock())
    api.history.return_value = dict(code=-50, message=message)
    assert client.history({})['s'] == 'error'
    api.history.return_value = dict(code=-50, message=message, data=['Daily limit exceeded'])
    with pytest.raises(Fatal):
        client.history({})


@pytest.mark.parametrize('error', [
    requests.exceptions.ChunkedEncodingError, requests.exceptions.ContentDecodingError])
@pytest.mark.parametrize('swallowed', [False, True])
def test_body_read_retries(error, swallowed):
    api, limiter = Mock(), Mock()
    session = api.service.session
    session.request.side_effect = [error(), Mock(status_code=200)]

    def history(data):
        if swallowed:
            try:
                session.request('GET', 'test')
            except error:
                return dict(code=-99)
        elif limiter.acquire.call_count == 1:
            raise error()
        return dict(s='ok')

    api.history.side_effect = history
    client = MarketClient(api, limiter, sleep=Mock())
    assert client.history({})['s'] == 'ok'
    assert limiter.acquire.call_count == 2


@pytest.mark.parametrize('error', [requests.exceptions.InvalidURL, requests.exceptions.MissingSchema])
def test_invalid_request_not_retried(error):
    api = Mock()
    api.history.side_effect = error()
    with pytest.raises(error):
        MarketClient(api, Mock(), sleep=Mock()).history({})
    assert api.history.call_count == 1


def test_redact_raw_jwt(caplog):
    api = Mock()
    token = 'eyJfake_header.body-123.signature_456'
    api.history.return_value = dict(code=-50, message='bad input', data=[f'APP-100:{token}'])
    response = MarketClient(api, Mock()).history(dict(detail=token))
    assert token not in caplog.text
    assert response['data'] == ['APP-100:[REDACTED]']
