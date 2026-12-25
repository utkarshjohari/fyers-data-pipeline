# Repository Guidelines

## Project Structure

The Python scripts in `src/` collect one-minute spot and expired options data from FYERS. The tracked `symbols.json` maps tickers to FYERS symbols and output directories. Both fetchers load it at import time. Keep shared paths, request limits, and history settings in `src/config.py`.

Parquet files go in `data/`. The pipeline records progress in `state/checkpoint.sqlite` and missing data in `state/missing_data.csv`. Keep these local files out of Git.

## Local Setup and Commands

Run commands from the repository root. The scripts need no build step.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install fyers-apiv3 python-dotenv requests numpy pandas pyarrow duckdb pyyaml pytest
```

For live downloads, set `FYERS_CLIENT_ID`, `FYERS_SECRET_KEY`, and `FYERS_REDIRECT_URI` in `.env`. Run `python src/auth.py` and save the printed token as `FYERS_ACCESS_TOKEN` in the same file. Keep tokens and redirect URLs containing authorization codes out of logs and pull requests.

- Run `python src/build_symbols.py` only when refreshing the symbol list. It overwrites `symbols.json`, so review the diff.
- Run `python src/fetch_spot.py` first to populate spot history.
- Run `python src/fetch_options.py` next. It uses spot prices to select strikes near the money.

## Coding Style

Use four-space indentation, `snake_case` for modules and functions, and `UPPER_CASE` for constants. Follow the type hints in `src/fetch_options.py` and keep script entry points under a `__main__` guard. No formatter or linter is configured.

## Testing

Run `python src/dry_run.py` for an offline smoke test. Check the selected strike range and confirm the script reports a compressed Parquet size. It uses synthetic candles and removes its temporary output. No test framework or coverage threshold is configured.

## Commits and Pull Requests

Recent commits include the initial pipeline and a follow-up hardening checkpointing, date anchoring, and error logging. Use a short, descriptive subject such as `Handle missing spot candles during strike selection`. In pull requests, explain the change, link relevant issues, report checks run, and flag any changes to output schemas or checkpoint compatibility.

Never read, print, or modify .env.
Write reusable Python/DuckDB scripts that process data/ Parquet files locally instead of trying to read raw data into context.
Keep 1m Parquet files read-only; write backtest outputs to a results/ folder.