from dataclasses import dataclass, field
from typing import Protocol, Iterator
import pandas as pd


@dataclass(frozen=True)
class Signal:
    trigger: pd.Timestamp
    entry: pd.Timestamp
    side: str
    stop: float | None
    alert: dict
    streak: int = 0
    required_dte: int | None = None
    size_from_stop: bool = False


@dataclass
class Trade:
    fields: dict


@dataclass(frozen=True)
class SkipRecord:
    reason: str
    symbol: str
    timestamp: object
    strategy: str
    config_id: str
    detail: str
    severity: str = 'skip'


@dataclass
class StrategyResult:
    strategy: str
    symbol: str
    config_id: str
    trades: list = field(default_factory=list)
    skips: list = field(default_factory=list)
    busy: object = None

    def log(self, ts, code, detail='', severity='skip'):
        self.skips.append(SkipRecord(code,self.symbol,ts,self.strategy,self.config_id,detail,severity))


class Strategy(Protocol):
    def __call__(self, market, params: dict, result: StrategyResult) -> Iterator[Signal]: ...
