# Offline backtesting

From the repository root activate `.venv`. The lab uses DuckDB, pandas, NumPy, PyArrow and PyYAML. It never authenticates to a broker. The first command creates temporary invented prices, runs a reduced grid (including a two-day IV window) and deletes the inputs. It tests the software only.

```sh
source .venv/bin/activate
python3 -m backtest.run_all --mode synthetic --seed 42
pytest -v
```

## Pre-live-run blockers

Resolve these inputs before using historical results for live decisions. The repository leaves the reference values unpopulated.

- Populate `holidays` in `configs/global.yaml` with the exchange calendar. Otherwise DTE uses weekdays and whole absent sessions generate warnings only. With a populated calendar, each missing scheduled session counts as 375 minutes against `max_spot_gap_minutes`.
- Verify `monthly_expiries` by ticker. Use `complete_expiry_months` to certify months where all expiries are available and the last discovered expiry can be used. Explicit dates take precedence. Without either source the final NIFTY50 expiry is unclassified. Stocks and BANKNIFTY after weekly cessation are monthly-only.
- Supply `stock_lot_sizes` and check strike steps and the universe in `stocks/`. Missing lots default to one unit and missing stock steps use visible strike spacing.
- Supply `reference/earnings_calendar.csv` with columns `symbol,date` and dates in YYYY-MM-DD format. A missing calendar only raises a warning. The default blackout blocks entries on the event date and one trading session on each side (`pre=1`, `post=1`). A five-session daily trade can still enter two to four sessions before earnings and hold through the announcement. Set `earnings_blackout_pre_sessions` to at least 5 for that horizon and verify actual exit dates.

## Download coverage

`python src/fetch_options.py --monthly-lookback-days 45` uses the default minimum of 45 calendar days before monthly expiry, plus expiry day. This gives daily setups with a 10-session minimum DTE and rolls during the four-session physical guard overlapping history. Longer windows increase API calls, selected strikes and disk use. Use `--only-bucket` to tune a bucket or `--monthly-lookback-days 0` to disable overlap. Weeklies retain the window following the previous expiry.

Stocks and post-weekly BANKNIFTY get the extended window on every expiry. For markets with weeklies, the last reported expiry in each finished calendar month gets the extended window. Rerun after month end for the current month. Missing vendor dates can misidentify that candidate. This rule does not certify expiry types for backtesting. The downloader adds a nullable `window_start` column to SQLite option checkpoints. It rechecks previously completed monthly contracts when extending their window, merges observations and warns on conflicting duplicates. Both fetchers keep the latest observation. New option files use 8,192-row groups sorted by right, strike and timestamp.

## When downloads are ready

```sh
python3 -m backtest.run_all --mode check-schema
python3 -m backtest.run_all --mode stage0 --strategy ema5_bb --bucket NIFTY50
python3 -m backtest.run_all --mode full --strategy all
```

1. Check file columns, IST dates and null rates. Edit aliases and epoch units in `configs/global.yaml`. Timestamps must mark minute starts. Aware values are converted to IST. Naive values are rejected. Only regular session minutes are used. Incomplete bars cannot generate alerts.
2. Check downloaded dates and strikes against the reference inputs above, including days with overlapping expiries.
3. Start small. Use `--bucket NIFTY50`, `BANKNIFTY` or `stock`. With a named strategy, `--config` replaces its strategy YAML. With `all` it replaces global YAML. The full grid can be expensive. Limit grid axes for exploratory runs. Use a fixed `is_end_date` for repeatable sample labels as new dates arrive.
4. Open `results/<run_id>/summary.md` and `missing_data_report.md`. Check counts before judging performance. See each strategy's trades, skipped trades, grid metrics and splits. One row is one leg. Spot rows use CE for bearish and PE for bullish. Fees apply after slippage. Gross points include slippage. Daily drawdown uses realized P&L and configured capital. Sharpe includes flat days. Neighbor medians follow YAML grid order. A fragile spike exceeds twice its neighbor median and is positive.
5. Compare five receipts in `audit_samples/` with IST charts. Recheck an existing run with the same mode, inputs, settings and seed, adding `--audit-only --run-id <run_id>`. A mismatch raises an error. Keep original files and config unchanged for replay.

## Execution assumptions

EMA alerts replace earlier alerts. The first eligible minute starts at the exclusive alert close. A gap fills at open. Intraminute spot breaks use the following minute open for options. Entry Greeks come from the previous completed minute. EMA and Bollinger targets use the latest completed valid bar. IV rank uses prior-minute ATM IV and historical observations at the same clock time. The expiry search stops after 45 calendar days by default (`iv_max_calendar_days`). The random control shuffles all eligible offsets in the same half-hour, including earlier minutes and excluding the signal minute. It preserves direction, expiry and stop distance and matches delta within 0.05. It measures timing sensitivity. Unmatched entries are logged. Hold bars are trading minutes divided by timeframe length. Paired trades require both legs and split the normalized risk budget equally. A surviving leg can trail to breakeven starting the minute after the first hard stop. Missing exits beyond grace are excluded. Hourly option premiums appear in the ledger.

Verify pre-October 2024 tax assumptions, early lot sizes, exchange charges, broker tariffs and contract transitions with actual contract notes. Historical mode versions `stt` by sell date and `exchange` and `ipft` separately by each buy and sell date. Futures sensitivity uses the configured flat broker fee. There is no margin, liquidity or settlement model. The cost calculator supports exercise STT, while the simulator exits before settlement.
