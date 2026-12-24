# Offline backtesting

From the repository root activate `.venv`. The lab uses DuckDB, pandas, NumPy, PyArrow and PyYAML. It never authenticates to a broker. The first command creates temporary invented prices, runs a reduced grid (including a two-day IV window) and deletes the inputs. It tests the software only.

```sh
source .venv/bin/activate
python3 -m backtest.run_all --mode synthetic --seed 42
python3 -m unittest discover -v
```

## When downloads are ready

```sh
python3 -m backtest.run_all --mode check-schema
python3 -m backtest.run_all --mode stage0 --strategy ema5_bb --bucket NIFTY50
python3 -m backtest.run_all --mode full --strategy all
```

1. Check file columns, IST dates and null rates. Edit aliases and epoch units in `configs/global.yaml`. Timestamps must mark minute starts. Aware values are converted to IST. Naive values are rejected. Only regular session minutes are used. Incomplete bars cannot generate alerts.
2. Supply exchange holidays, verified monthly expiry dates by ticker, stock strike steps and stock lots before trusting historical results. Otherwise DTE counts weekdays, monthly indices use the last seven calendar days, stock step uses visible strike spacing and an unknown lot means one unit. The earnings file needs `symbol,date` (YYYY-MM-DD). Its blackout covers entry day. Stock buckets are discovered under `stocks/`. Check them against the expected universe.
3. Start small. Use `--bucket NIFTY50`, `BANKNIFTY` or `stock`. With a named strategy, `--config` replaces its strategy YAML. With `all` it replaces global YAML. The full grid can be expensive. Limit grid axes for exploratory runs. Use a fixed `is_end_date` for repeatable sample labels as new dates arrive.
4. Open `results/<run_id>/summary.md` and `missing_data_report.md`. Check counts before judging performance. See each strategy's trades, skipped trades, grid metrics and splits. One row is one leg. Spot rows use CE for bearish and PE for bullish. Fees apply after slippage. Gross points include slippage. Daily drawdown uses realized P&L and configured capital. Sharpe includes flat days. Neighbor medians follow YAML grid order. A fragile spike exceeds twice its neighbor median and is positive.
5. Compare five receipts in `audit_samples/` with IST charts. Recheck an existing run with the same mode, inputs, settings and seed, adding `--audit-only --run-id <run_id>`. A mismatch raises an error. Keep original files and config unchanged for replay.

## Execution assumptions

EMA alerts replace earlier alerts. Minute starts must be strictly later than alert close. A gap fills at open. Intraminute spot breaks use the following minute open for options. Entry Greeks come from the previous completed minute. Spot reversion targets use the alert's indicator levels. The random control samples a later minute in the same half-hour, direction and expiry within 0.05 delta. It measures timing sensitivity. Unmatched entries are logged. Hold bars are trading minutes divided by timeframe length. Paired trades require both legs. Missing exits beyond grace are excluded. Hourly option premiums appear in the ledger.

Verify pre-October 2024 tax assumptions, early lot sizes, exchange charges, broker tariffs and contract transitions with actual contract notes. Historical mode changes STT only. Futures sensitivity uses the configured flat broker fee. There is no margin, liquidity or settlement model. The cost calculator supports exercise STT, while the simulator exits before settlement.
