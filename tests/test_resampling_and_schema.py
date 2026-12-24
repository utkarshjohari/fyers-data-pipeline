from tests.conftest import Fixture
from backtest.data_loader import resample
from backtest.schema_adapter import adapt, Missing


class Schema(Fixture):
    def test_frames(self):
        df = self.m.spot.iloc[:375]
        bars = resample(df,'75m')
        assert len(bars)==5 and not bars.is_partial_bar.any()
        assert list(bars.index.strftime('%H:%M'))==['09:15','10:30','11:45','13:00','14:15']
        assert resample(df,'60m').iloc[-1].is_partial_bar
        assert resample(df.iloc[:-1],'75m').iloc[-1].is_partial_bar

    def test_alias(self):
        df = self.m.spot.reset_index().rename(columns={'timestamp':'ts'})
        assert 'iv' not in adapt(df,self.cfg)
        df.ts = df.ts.dt.tz_localize(None)
        with self.assertRaises(Missing):
            adapt(df,self.cfg)
