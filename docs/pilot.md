# Phase 1 pilot

See the [50-stock verification checklist](corporate_actions_checklist.md) before the stock pilot.

Populate reference/corporate_actions.csv from NSE Corporate Actions (Equities)
and NSE F&O circulars for contract adjustments. Use the bucket ticker, ISO ex-date,
split, bonus, rights, other or demerger, and a positive multiplier converting
FYERS adjusted history to traded prices (old traded price / adjusted price).
Use 1 for demergers. Include subsequent actions through the spot download date.
An empty file means no verified adjustments, not evidence of no events.

For dates before an action, contracts expired before the ex-date always use
the multiplier. For expiries on or after it, unadjusted applies the multiplier,
adjusted_by_exchange leaves prices on the adjusted strike basis. Verify the
policy against NSE circulars, FYERS contract listings and liquid parity before
trusting results. In particular compare RELIANCE September 2024 with October
and November around 2024-10-28. Do not infer the policy from the bonus ratio.
Explicitly test each candidate in an isolated pilot directory or clean checkout
with independent checkpoints. Never mix outputs across policy changes.

Parity compares the nearest liquid call-put spread's implied forward to spot.
Carry and dividends can cause deviations. Investigate mismatches before changing
thresholds. Missing pairs cannot certify adjustment. Signals and stops use
adjusted spot. Intrinsic settlement itself belongs to Phase 2.

## Live pilot for the operator

Use a private terminal, a Prime account and a clean pilot workspace. Authenticate
interactively. Store the resulting access token privately as FYERS_ACCESS_TOKEN.
Never paste the authorization redirect or token into a report. Check that the
spot jobs returned historical 1-minute rows in IST for both symbols. Stop for
any unexplained no_data chunk, schema error or incomplete expiry.

```sh
source .venv/bin/activate
export FYERS_PLAN=prime
python src/auth.py
# Save the new token privately before continuing.
python src/fetch_spot.py --only-bucket NIFTY50
python src/fetch_spot.py --only-bucket RELIANCE
python src/fetch_options.py --only-bucket NIFTY50 --from-date 2024-10-01 --to-date 2024-10-31 --max-expiries 2
# Confirm the corporate action input above before the stock download.
python src/fetch_options.py --only-bucket RELIANCE --from-date 2024-09-01 --to-date 2024-11-30 --max-expiries 3
python -m backtest.run_all --mode check-schema --bucket NIFTY50
python -m backtest.run_all --mode check-schema --bucket stock
python -m backtest.data_quality --only-bucket NIFTY50 --only-bucket RELIANCE
```

Date bounds select expiries inclusively. Discovery still writes the full
history in reference/expiries_SYMBOL.csv. Confirm the three distinct
RELIANCE months. Check state/missing_data.csv, including no_data contracts.
The first options run migrates the local SQLite table and revalidates legacy
rows. Back up the checkpoint before running if you need backward compatibility.
The shared SQLite limiter uses rolling seconds, minutes and 24 hours, including
restarts. Other accounts or applications on different machines are outside
its scope. Use FYERS_RATE_BUFFER to reduce the default 0.9 if needed.

Inspect results/data_quality/*_summary.csv and the contract-day CSVs. Each
target hit rate divides qualifying liquid side-minutes by twice the observed
spot minutes in that window. Delta hits use absolute delta within 0.05.
Stock step uses the smallest positive spacing in the downloaded strikes.
Window bounds come from SQLite when available. Missing contract days may
precede listing. The expected calendar uses weekdays less configured holidays,
plus observed spot dates for diagnostics. Compare special sessions with NSE
F&O trading holiday and special-session circulars.

Compare volume frequency counts and non-divisible rows to the effective
NSE F&O market lot circulars and historical contract master for each expiry.
The current stock lot snapshot is only a diagnostic candidate. Confirm whether
FYERS reports units or lots independently. Divisibility alone does not prove
units. Confirm paired minute counts and forward deviations on both sides of
the action. Resolve any CORP_ACTION_MISMATCH before proceeding.

Only after checks pass, generate five index trade receipts with a one-variant
grid. The full runner here is for inspecting charts only. Missing-exit handling,
expiry substitution and statistical validity remain open. Use a fresh run ID
on repeats.

```sh
python -m backtest.run_all --mode full --strategy short_strangle --config docs/pilot_strangle.yaml --bucket NIFTY50 --seed 42 --run-id pilot-index
cat results/pilot-index/audit_samples/short_strangle_5_random_trades.md
```

Check five receipts against real IST charts for entry and exit timestamps,
spot price, expiry, strike, side, option OHLC, trigger and modeled slippage.
If fewer than five exist, report the shortfall and skip reasons. Return only
sanitized summaries, checkpoint statuses and chart findings.

### Expiry parity checkpoints

A download publishes Parquet and commits contract progress with a provisional
partial status before evaluating parity. At least 10 matched liquid minutes
are required. With fewer pairs, an otherwise complete expiry is marked
parity_unavailable, a warning reused on rerun. Review these before analysis.
With sufficient pairs, the median deviation above the bucket threshold or
more than 5% of deviations above it produces parity_failed. The engine
blocks that expiry and retains its separate entry-minute check.

An entirely disjoint spot and listed strike range blocks candle requests.
Use --allow-parity-fetch (alias --retry-parity-failed) for investigation.
The override retains the post-download parity test. Editing the symbol's
action records invalidates the cached evaluation. Re-run the downloader
before using the new assumptions. Restart the engine to reload checkpoints.

### Interrupted option downloads

Review FAILED_BUCKETS and FAILED_EXPIRIES after each run, then inspect
state/missing_data.csv for contract details. A nonzero exit can accompany
successful later downloads. Fatal quota or authentication failures stop the
entire process immediately. A mid-expiry stop publishes fetched contracts
with status partial. After resolving the cause, repeat the original command.
Saved contracts covering the requested window are reused. Empty responses
from an interrupted batch are requested again.

### Risk basis for action dates

Sizing and delta-based option R convert the adjusted entry distance to
contract units using the entry date and selected expiry. The adjusted spot
series still drives stops, targets, breakeven and spot R. Premium hard stops,
credit targets and trailing premium stops already use option quotes.

The overnight test covers a continuing contract with exchange-adjusted
strikes. The engine assumes the same contract identity and lot count through
exit. It does not reconstruct demerger settlements, early termination or
mid-hold changes of strike or quantity. Flag any such receipt for manual
review before relying on it. Trade-level settlement remains outside Phase 1.

### First supported history window

The shared MIN_HISTORY_DATE is 2022-01-01. The 2022-01-27 monthly
expiry starts on January 1, only 26 calendar days before expiry instead
of 45. The downloader and quality report require no 2021 sessions.
LOOKBACK_CLAMPED identifies a shortened window. BEFORE_MIN_HISTORY_DATE
identifies excluded expiries or older rows in local files. The discovery
CSV retains the full list, and the quality report leaves Parquet unchanged.
