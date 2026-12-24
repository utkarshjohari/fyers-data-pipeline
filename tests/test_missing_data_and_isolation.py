from tests.conftest import Fixture
from backtest.options_engine import Market,MIN,simulate


class Isolation(Fixture):
    def test_missing(self):
        path = self.m.files[min(self.m.files)]
        import pandas as pd
        df = pd.read_parquet(path).drop(columns=['delta','iv'])
        for grace,expected in [(1,'DELAYED_EXIT_BAR'),(7,'missing_data_exit')]:
            df[~df.timestamp.between(self.t+5*MIN,self.t+(4+grace)*MIN)].to_parquet(path)
            m = Market(self.db,self.m.path,self.cfg)
            for strike,code in [('steps8','STRIKE_OUT_OF_RANGE'),('delta0.3','MISSING_GREEKS'),('atm',expected)]:
                self.setUp()
                simulate(m,lambda *_:[self.s],self.p|dict(strike=strike),self.r)
                assert self.r.skips[-1].reason==code,self.r.skips
