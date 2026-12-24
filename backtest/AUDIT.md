# Offline integrity audit

All checks use invented prices. The supplied lot and fee schedules were applied offline. No live data or external records were consulted.

## Time, inputs and signals

- A completed bar is available at its exclusive close. A 09:15–09:19 alert can break at 09:20. A gap through the level enters at that open. An intraminute break enters at the next minute's open. A 09:15 option entry requires a snapshot from 15:29 of the prior observed spot session. This may be stale after a holiday. The chosen strike must also have an entry quote.
- The old adapter silently removed out-of-session rows, while direct resampling could generate invalid bars. Both paths now log OUT_OF_SESSION_DROPPED counts and restrict timestamps to [09:15, 15:30) IST. This excludes evening Muhurat rows by time. Special sessions inside normal hours require a calendar. The adapter converts epoch seconds and zone-aware timestamps to IST, rejects naive timestamps and preserves contract symbols. Invalid OHLC rows are treated as missing minutes.
- DUPLICATE_BAR_DROPPED counts identical normalized records across the requested rows, including across Arrow batches. Spot keys use timestamp. Option keys add right and strike. Disagreement in OHLC, volume, contract symbol, open interest or Greeks raises DUPLICATE_BAR. Loader warnings use Python logging, outside the per-strategy skipped-trade files.
- is_session_stub describes scheduled shortening. is_incomplete_bar compares observed valid minutes with scheduled minutes. is_partial_bar retains either condition for diagnostics. is_valid_bar excludes scheduled stubs and uses min_bar_coverage on 75m and 1D (default 0.90), with complete coverage elsewhere. A 374-minute day qualifies. Missing and stub bars do not age, cancel or replace swing alerts. Their observed minutes may still break an existing alert. Intraday state resets across sessions even if the closing bars are absent.
- EMA and Bollinger exits previously used alert snapshots. They now use the last valid bar with close time at or before each minute. Stock gaps compare the 09:15 open with the last observed session's 15:29 close, require a positive prior close, and enter at 09:16. New stock positions use the first otherwise eligible expiry outside the physical guard. Existing positions exit when DTE reaches four or less under the default config.
- ORB excludes the breakout candle from its range. IV rank uses the previous completed minute and earlier sessions at the same clock time. Strangles and expiry decay use the configured entry minute and prior-minute snapshot. Expiry decay now carries required DTE on the signal, avoiding mutation of shared grid parameters. Each stage has its own result and busy time. Market caches hold shared observations and indicators, cleared between bucket runs. Failed file reads remain memoized for the market lifetime.

## Execution and accounting

- Gaps previously invalidated a trade on the first missing minute. SPOT_GAP_WARNING includes the prior timestamp, resumption timestamp and number of missing regular minutes. Time stops include these minutes. The default hard limit is five consecutive minutes. The separate option exit grace still applies. Missing observations do not establish whether a stop or target traded during the gap.
- Full absent weekdays between observed sessions generate CALENDAR_GAP_WARNING and consume no holding minutes. An outage lasting an entire day is indistinguishable from an unconfigured holiday. Populate holidays to obtain reliable DTE, expiry eligibility and delivery guards. Expired and intraday positions cannot use a later session for a missing closing fill.
- Delta selection drops individual unavailable deltas with PARTIAL_GREEKS_NA. No usable delta raises MISSING_GREEKS. Decimal boundary rounding and strike matching use small tolerances in units of the strike step. Risk-normalized sizing uses the configured delta fallback for directional signals. Stopless option signals use premium risk per leg. Fixed lots do not depend on width.
- Simultaneous leg exits prioritize a hard stop regardless of list order. The other leg is replayed with a breakeven stop effective in that minute. This conservative stop-first convention assumes an intraminute order that one-minute OHLC cannot prove.
- The old r_multiple_realized mixed units. spot_r_multiple uses signed raw underlying movement divided by initial spot-stop distance. option_r_multiple uses premium points after slippage and before charges divided by the initial estimate. An explicit option stop or absence of a spot stop uses entry fill times (hard stop multiple minus one). Otherwise the estimate is absolute entry delta times spot risk, with fallback_delta for absent or zero delta. Undefined R is null. option_risk_basis identifies the choice. entry_regime follows entry, expiry_regime follows contract expiry, falling back to entry for spot. Cutovers are inclusive on 2024-11-20 and 2025-09-01. Regimes label calendar eras.
- The configured charge arithmetic uses two orders, sell-side STT, buy-side stamp duty, both sides for exchange, IPFT and SEBI, and GST on brokerage, exchange, IPFT and SEBI. No per-line rounding. Historical STT uses the sell date, current_2026 the latest configured row. Exchange and IPFT use each side’s trade date in historical mode. Lot tables use contract type, expiry and entry date. Stage 0 uses a monthly proxy expiring on the entry date. The synthetic checks verify arithmetic and boundaries only. Historical rates marked unverified and stock lot defaults need independent confirmation.
- Overlapping variants previously inflated aggregate drawdown against one capital allocation. Daily curves now average across launched configurations (including cash for zero-trade variants), summing legs and symbols within each. Flat dates count, initial capital is a peak, and later exits remain in entry-based splits. Zero-trade curves have zero drawdown and undefined Sharpe. Sharpe uses annualized mean divided by sample standard deviation of daily realized P&L. These are realized curves without intratrade marking. Summary totals still pool trades.
- Spot checks recalculate EMA and population Bollinger bands, qualification, break timing, spot and premium fills, R, slippage, charges and P&L. They use the supplied market and sampled rows. They do not prove that every possible earlier exit was absent, certify source authenticity or validate an entire ledger. Regenerate older ledgers before using the updated audit.

## Scale

Run `python3 -m backtest.benchmark_stage0` for 1,250 synthetic sessions, 468,750 spot rows and one 5m EMA5/BB20 intraday r2 configuration. The timer separates loading from simulation including resampling. Linux peak RSS covers the whole process including synthetic generation. Reporting, full-grid repetitions and option chains are excluded.

The alert scan finds the first breach in each bar using arrays and keeps execution sequential. The earlier spot-only test ran 468,750 rows in 14.563 seconds after loading, with 336.0 MiB process peak RSS.

## Current changes by file

| File | Change and rationale |
| --- | --- |
| `configs/global.yaml` | Separate expiry schedules by type and date, existing-contract revisions, fee tables, lot aliases, certified months and random retry limit. |
| `configs/stock_extreme_fade.yaml` | Configure one trading session before and after announcements by default. |
| `backtest/config_loader.py` | Validate positive retry limits and nonnegative blackout defaults. |
| `backtest/costs_and_lots.py` | Resolve expiry type, quarterly revisions, per-side exchange/IPFT and premium-based risk sizing. |
| `backtest/options_engine.py` | Resolve monthly eligibility, validate vendor lots, use entry and exit fee dates, reject bad fills, isolate replay warnings and lazily read large chains. |
| `backtest/schema_adapter.py` | Normalize lot metadata and invalidate nonpositive option OHLC, preserving positive ₹0.05 prices. |
| `backtest/data_loader.py` | Share normalization and duplicate checks with filtered DuckDB relations. Scan timestamp coverage in batches. |
| `backtest/run_all.py` | Collect daily gap records once, track coverage and launches, and retry matched controls inside each half hour. |
| `backtest/metrics.py` | Include idle variants, use symbol-session exposure capacity, and prevent nonpositive plateaus. |
| `backtest/reporting.py` | Restrict split calendars, report denominators, export complete structured logs, bound Markdown and report control failures. |
| `backtest/audit_spotcheck.py` | Reconstruct the effective Stage 0 stop, independently check lots and per-side fees, and request only the sampled contract. |
| `backtest/strategies/iv_regime_mr.py` | Fetch completed-minute snapshots without loading a whole month and reject nonpositive ATM IV. |
| `backtest/strategies/orb_option_sell.py` | Log fully absent as well as partial opening ranges. |
| `backtest/strategies/stock_extreme_fade.py` | Build the earnings window using configured holidays and weekdays. |
| `backtest/benchmark_options.py` | Generate the monthly chain and measure the options worker in separate processes. |
| `tests/test_costs_and_lots.py` | Make contract types explicit in existing tests. |
| `tests/test_schedules_and_reporting.py` | Test all supplied lot and rate boundaries, aggregation, split denominators and profitability criteria. |
| `tests/test_execution_guards.py` | Test control retries, metadata, replay, sizing, price validity, calendars, audits and eager/lazy parity. |
| `backtest/AUDIT.md` | Document this verification and operational limitations. |

### Critical logic changes (abridged)

```diff
- units = lot(c, m.symbol, e or t.date())
+ units = lot(c, m.symbol, e or t.date(), is_monthly=monthly, trade_date=t)

- txn = turnover * cfg['exchange'][i]
- fund = turnover * cfg['ipft']
+ txn = both_sides('exchange')
+ fund = both_sides('ipft')

- for missing in expected.difference(group.index):
-     skips.append(SkipRecord(...))
+ health.extend(spot_gaps(m))  # once per bucket, before strategy iteration

- daily /= df.config_id.nunique()
+ daily /= launched

- self.contract = lru_cache(64)(self._contract)
+ self.contract = lru_cache(8)(self._contract)
+ # Large files stay as filtered DuckDB relations in the two-expiry cache.
```

## Calendar and cost conventions

The implementation uses the provided transition rules for NSE/FAOP/64625, 64672, 67372 and 70616. NIFTY50 weekly and monthly 75-unit expiries begin 2025-01-02 and 2025-02-27 respectively. The 65-unit schedules begin 2026-01-06 and 2026-01-27. BANKNIFTY uses its monthly schedule after weekly cessation. Missing type raises during the specified NIFTY split window from 2024-12-20 through 2025-02-26. The second supplied January 2025 interval is contained in that window. For existing March, June, September and December monthly expiries, entry dates before the supplied EOD revisions use the old size. The engine fixes units at entry. It does not model a position adjustment during a holding period spanning an EOD revision.

Populate `monthly_expiries` by symbol from an exchange calendar, or certify an entire month with `complete_expiry_months` before using the latest discovered expiry. For example, the following illustrates the two independent mechanisms.

```yaml
monthly_expiries: {NIFTY50: ['2025-01-30']}
complete_expiry_months: {NIFTY50: ['2025-02']}
```

Without either input the last discovered NIFTY expiry remains unclassified. The engine logs INCOMPLETE_EXPIRY_MONTH, skips uncertain monthly-only entries and rejects ambiguous sizing. Stock contracts and post-weekly BANKNIFTY are monthly-only. Vendor lot columns lot_size, market_lot and lotsize are checked against the schedule. A mismatch skips the trade. External contract-master files are not auto-discovered.

In historical mode, exchange and IPFT use separate tables and each side’s trade date. Before 2024-10-01 the assumed retail pass-through approximates volume-slab charges. Later rates follow the supplied NSE/FA/64323 and 73061 schedules. Current mode uses the latest configured row on both legs. GST includes brokerage, exchange, IPFT and SEBI once. Synthetic checks establish arithmetic against supplied inputs only.

## Blind-spot review and interpretation

- `short_strangle.py` takes the previous minute’s high and low. `expiry_day_decay.py` preserves them while attaching required DTE. This width can be zero. With risk normalization each stopless leg now budgets entry premium after slippage times (hard stop multiple minus one) times lot size. A pair can consume twice the per-leg target. Expensive contracts can still legitimately exceed the risk limit.
- ORB starts after the exclusive range close. IV percentiles use the preceding minute and earlier sessions only. The extra checks cover a missing opening range and invalid zero IV.
- `tests/conftest.py` uses temporary synthetic Parquet and a class-scoped market. New execution tests construct a fresh market per test to isolate cache mutations. The module is `costs_and_lots.py`. No singular module was found.
- Reviewed all six strategy YAMLs. EMA has separate intraday and swing frames. ORB uses 15m, 30m and 60m. IV uses prior-session lookbacks. Strangle and expiry-decay clocks follow the session open and use the previous minute. Stock fade uses monthly contracts and independent blackout settings. The blackout is entry-based, not a guarantee against an announcement later in a swing.
- Random controls shuffle valid clock offsets in the same half hour, including earlier minutes. They preserve absolute risk in spot points on the correct side of the shifted price, expiry and delta within 0.05. Up to 15 trials are allowed by default. Earlier controls are retrospective comparisons. Match availability and selecting only completed trades can bias comparisons.
- Daily gap health counts incomplete observed sessions once per symbol and date. Fully absent dates need a calendar. Markdown shows bounded summaries, with full events in CSV. Option coverage means at least one in-session timestamp on an observed spot date. It does not imply every strike was tradable. Regime curves restrict calendar dates by regime and retain actual exits. Symbol splits use their own coverage. Direction, DTE, timeframe and configuration splits retain all applicable covered sessions. Exposure capacity counts symbol-days across launched variants.
- A plateau requires positive Sharpe and positive neighbor median. This is a screening criterion, not evidence of predictive performance.

## Non-spot memory check

Run `python3 -m backtest.benchmark_options`. One synthetic month has 22 sessions × 375 minutes × 201 strikes × two rights = 3,316,500 rows. It includes OHLC, volume, OI, symbol, IV and Greeks. A second expiry path hard-links the same bytes to exercise two cache keys. Both paths use synthetic contents, grouped by contract. The reader has a fresh process and uses Linux ru_maxrss. Generation is excluded.

| Measurement | Peak RSS | Multiple of one 245.68 MiB file |
| --- | ---: | ---: |
| Original eager reader, first expiry | 1,920.4 MiB | 7.82× |
| Original reader, two expiries and 64 contracts | 2,991.3 MiB | 12.18× |
| Revised reader, 64 contract requests and one full option trade | 283.0 MiB | 1.15× |

The final trade caused one additional contract miss. The two-entry expiry cache retained DuckDB relations and the contract cache retained eight histories. The benchmark fails above 3× one file. The normal engine switches to filtered reads above 16 MiB or 150,000 rows. Small files retain eager indexing. In the lazy path duplicate and price checks apply to requested rows. Unvisited rows require separate validation. Standalone full-file read and check-schema can still materialize a file. Use one process initially. There is no workers flag. Real row-group layouts, chains with many more strikes, larger finding logs, full grids, cold disk and multiple workers were not benchmarked.

## Verification results

The final verbose pytest run passed all 85 tests in 109.62 seconds, including the 37 earlier regressions. Compilation and Git whitespace checks passed. The seed-42 integration test ran all six strategies and produced five sampled audit receipts per strategy. It matched 789 of 792 random controls. The three exhausted controls had 45 expiry or delta mismatches. Full logs are in `results/verification/pytest-final.txt` and `results/verification/options_rss.txt` in this workspace.
