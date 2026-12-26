from contextlib import closing
import logging
import random
import re
import sqlite3
import time

import requests


class Fatal(RuntimeError):
    """Do not continue with another symbol."""


LIMITS = {'prime': (10,500,500000), 'standard': (5,50,5000)}
RETRYABLE_NETWORK_ERRORS = (
    requests.ConnectionError, requests.Timeout, TimeoutError, ConnectionError,
    requests.exceptions.ChunkedEncodingError, requests.exceptions.ContentDecodingError,
)
TRANSIENT = re.compile(
    r'something went wrong|unexpected error|time[ -]?out|timed out|bad gateway|'
    r'internal server error|service unavailable|gateway error|\b50[0234]\b', re.I)
SECRET = re.compile(r'token|secret|authorization|redirect|password|auth_code|client_id', re.I)


def require_plan(plan, options=False):
    if plan not in LIMITS or (options and plan != 'prime'):
        raise Fatal('Set FYERS_PLAN to prime for options, prime or standard for spot')


class Limiter:
    """Shared rolling quotas across sequential scripts and processes on this host."""
    def __init__(self, path, plan, buffer=.9, clock=time.time, sleep=time.sleep):
        require_plan(plan)
        self.path, self.clock, self.sleep = path, clock, sleep
        self.limits = [int(n*buffer) for n in LIMITS[plan]]
        if not 0 < buffer <= 1 or not min(self.limits):
            raise Fatal('INVALID_RATE_BUFFER')
        path.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(path)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS calls (ts REAL)')
            db.execute('CREATE INDEX IF NOT EXISTS calls_ts ON calls(ts)')

    def acquire(self):
        while True:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('BEGIN IMMEDIATE')
                now = self.clock()
                db.execute('DELETE FROM calls WHERE ts <= ?', (now-86400,))
                delay = 0
                for period, limit in zip((1,60,86400),self.limits):
                    if period == 86400:
                        count = db.execute('SELECT count(*) FROM calls').fetchone()[0]
                    else:
                        count, first = db.execute(
                            'SELECT count(*),min(ts) FROM calls WHERE ts > ?', (now-period,)
                        ).fetchone()
                    if count >= limit:
                        if period == 86400:
                            raise Fatal('DAILY_QUOTA_BUFFER')
                        delay = max(delay, first+period-now+.001)
                if not delay:
                    db.execute('INSERT INTO calls VALUES (?)',(now,))
                    return
            self.sleep(delay)


def sanitized(value):
    if isinstance(value,dict):
        return {k:('[REDACTED]' if SECRET.search(str(k)) else sanitized(v))
                for k,v in value.items()}
    if isinstance(value,list):
        return [sanitized(v) for v in value]
    if isinstance(value,str):
        value = re.sub(r'eyJ[\w-]+\.[\w-]+\.[\w-]+', '[REDACTED]', value)
        return re.sub(r'(?i)(?:https?://\S+|bearer\s+\S+|(?:token|secret|auth_code)=\S+)',
                      '[REDACTED]',value)
    return value


def error_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list,dict)):
        for item in (value.values() if isinstance(value,dict) else value):
            yield from error_strings(item)


class MarketClient:
    """Synchronous SDK adapter restricted to four read-only market data GETs."""
    def __init__(self, sdk, limiter, sleep=time.sleep):
        self.sdk, self.limiter, self.sleep = sdk, limiter, sleep
        session = sdk.service.session
        send = session.request

        def request(method, *args, **kwargs):
            kwargs['timeout'] = 30
            kwargs['allow_redirects'] = False
            try:
                response = send(method,*args,**kwargs)
            except RETRYABLE_NETWORK_ERRORS as exc:
                # The SDK catches exceptions and can return an empty -99.
                self.network = type(exc).__name__
                raise
            self.status = response.status_code
            return response
        session.request = request

    def history(self, payload):
        return self._get(self.sdk.history,payload)

    def expiry_dates(self, payload):
        return self._get(self.sdk.expiry_dates,payload)

    def history_underlying_symbols(self, payload):
        return self._get(self.sdk.history_underlying_symbols,payload)

    def fno_historical_data(self, payload):
        return self._get(self.sdk.fno_historical_data,payload)

    def _get(self, fn, payload):
        for attempt in range(4):
            self.limiter.acquire()
            self.status = self.network = None
            try:
                resp = fn(data=payload)
            except RETRYABLE_NETWORK_ERRORS as exc:
                self.network = type(exc).__name__
                resp = {}
            if self.network:
                resp = dict(s='error',message=self.network)
            if not isinstance(resp,dict):
                resp = dict(s='error',message='INVALID_RESPONSE',body=resp)
            status = self.status
            code = str(resp.get('code',''))
            message = ' '.join(str(resp.get(k,'')) for k in ('message','errmsg','msg')).lower()
            quota_text = message
            if code.startswith('-') or resp.get('s') == 'error' or (status and status >= 400):
                quota_text += ' ' + ' '.join(error_strings(resp.get('data'))).lower()
            # Date range validation can say "limit exceeded" alongside real quota errors.
            quota_text = re.sub(r'\bdate[ -]range\s+limits?\b', ' ', quota_text)
            fatal = (status in (401,403,429) or code in {
                '429','-429','-360','-8','-15','-16','-17','401','-352','403'}
                or re.search(r'quota|rate.?limit|too many requests|\blimit exceeded|\b429\b',quota_text)
                or (code == '-50' and re.search(r'\b(?:limits?|plans?)\b',quota_text))
                or re.search('invalid (access )?token|token.*(expired|invalid)|unauthorized|permission denied',message))
            server = (status is not None and 500 <= status < 600) or bool(re.fullmatch(r'5\d\d',code))
            retry = self.network or server or (code == '-99' and TRANSIENT.search(message))
            if not resp.get('s') and code == '200':
                resp = resp | {'s':'ok'}
            if not fatal and not retry and resp.get('s') in ('ok','no_data') and (
                    status is None or status < 400) and not code.startswith('-'):
                return resp
            clean = sanitized(resp)
            category = 'FYERS_FATAL' if fatal else ('PARAMETER_ERROR' if code=='-50' else 'FYERS_ERROR')
            logging.error('%s attempt=%d HTTP=%s payload=%s response=%s',
                          category,
                          attempt+1,status,sanitized(payload),clean)
            if fatal:
                raise Fatal(f'FYERS_FATAL HTTP={status} code={code}')
            if not retry or attempt == 3:
                return clean | {'s':'error', 'http_status':status}
            self.sleep(2**attempt + random.uniform(0,.5))


def paced_call(fn, payload: dict) -> dict:
    resp = fn(payload)
    if not isinstance(resp, dict):
        raise RuntimeError(f"Unexpected FYERS response type: {type(resp).__name__}")
    return resp


def deduplicate(frame, keys, path):
    repeated = frame.loc[frame.duplicated(keys, keep=False)]
    if not repeated.empty and repeated.drop_duplicates().duplicated(keys).any():
        logging.warning("Conflicting duplicate bars in %s, keeping latest observations", path)
    return frame.drop_duplicates(keys, keep="last")
