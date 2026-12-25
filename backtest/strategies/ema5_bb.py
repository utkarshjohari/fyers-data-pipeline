from enum import Enum, auto
from types import SimpleNamespace
import numpy as np
import pandas as pd
from .base import Signal


class State(Enum):
    IDLE = auto()
    BEAR_ARMED = auto()
    BULL_ARMED = auto()


def indicators(bars, p):
    df = bars.loc[bars.is_valid_bar].copy()
    df['ema5'] = df.close.ewm(span=5, adjust=False).mean()
    window = df.close.rolling(p.get('bb_length',20))
    df['mid'] = window.mean()
    spread = p.get('bb_std',1.5)*window.std(ddof=0)
    df['upper'], df['lower'] = df.mid + spread, df.mid - spread
    return df


class Machine:
    def __init__(self, p):
        self.p = p
        self.reset()

    def reset(self):
        self.state = State.IDLE
        self.active_alert = None
        self.age = self.streak = 0

    def complete(self, bar):
        if not bar.get('is_valid_bar', not bar.get('is_partial_bar', False)):
            return
        if any(np.isnan(bar[key]) for key in ('upper','lower','ema5')):
            return
        close = bar['close']
        wick = self.p.get('clearance_mode','wick') == 'wick'
        bear = (bar['low'] if wick else close) > max(bar['upper'],bar['ema5'])
        bull = (bar['high'] if wick else close) < min(bar['lower'],bar['ema5'])
        if bear or bull:
            if self.p.get('max_width') and bar['high']-bar['low'] > self.p['max_width']:
                self.reset()
                return
            state = State.BEAR_ARMED if bear else State.BULL_ARMED
            self.streak = self.streak+1 if self.state == state and self.age == 0 else 1
            self.state, self.active_alert, self.age = state, bar, 0
        elif self.active_alert:
            self.age += 1
            crossed = close <= bar['ema5'] if self.state == State.BEAR_ARMED else close >= bar['ema5']
            if ((crossed and self.p.get('cancel_on_ema5_close',True))
                    or self.age >= self.p.get('max_bars_before_cancel',3)):
                self.reset()

    def trigger(self, t, row):
        a = self.active_alert
        if not a or t < a['bar_close_ts']:
            return
        bear = self.state == State.BEAR_ARMED
        level = a['low'] if bear else a['high']
        if (row.low < level if bear else row.high > level):
            gap = row.open < level if bear else row.open > level
            entry = t if gap else t + pd.Timedelta(minutes=1)
            signal = Signal(t,entry,'CE' if bear else 'PE',a['high' if bear else 'low'],a,self.streak)
            self.reset()
            return signal


def signals(m,p,result):
    machine = Machine(p)
    bars = m.indicators(p)
    valid = iter(bars.itertuples(index=False))
    last_day = None
    frames = m.bars(p)
    index = m.spot.index
    starts = index.searchsorted(frames.index)
    ends = index.searchsorted(frames.bar_close_ts)
    lows, highs, opens = (m.spot[k].to_numpy() for k in ('low','high','open'))
    for bar, start, end in zip(frames.itertuples(), starts, ends):
        if last_day != bar.Index.date() and (p.get('intraday') or any(
                str(last_day) < ex <= str(bar.Index.date()) for ex in getattr(m,'demergers',()))):
            machine.reset()
        last_day = bar.Index.date()
        if machine.active_alert:
            alert = machine.active_alert
            broken = (lows[start:end] < alert['low'] if machine.state == State.BEAR_ARMED
                      else highs[start:end] > alert['high'])
            hits = np.flatnonzero(broken)
            if hits.size:
                i = start + hits[0]
                row = SimpleNamespace(open=opens[i], low=lows[i], high=highs[i])
                sig = machine.trigger(index[i], row)
                if sig:
                    yield sig
        if bar.is_valid_bar:
            completed = next(valid)
            if result.busy is None or bar.bar_close_ts > result.busy:
                machine.complete(completed._asdict())
        if p.get('intraday') and bar.bar_close_ts.hour == 15 and bar.bar_close_ts.minute >= 15:
            machine.reset()
