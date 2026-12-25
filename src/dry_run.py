import numpy as np
import pandas as pd
import config
import yaml
from actions import width
from fetch_options import select_atm_contracts

def main():
    # 1. Simulate 5 trading days of 1-minute Nifty spot candles (375 mins/day)
    times = []
    for day in range(5):
        day_start = pd.Timestamp("2025-09-03 09:15:00", tz="Asia/Kolkata") + pd.Timedelta(days=day)
        times.extend([day_start + pd.Timedelta(minutes=i) for i in range(375)])

    rng = np.random.default_rng(42)
    closes = 24500 + np.cumsum(rng.normal(0, 6, size=len(times)))
    spot_window = pd.DataFrame({"timestamp": times, "close": closes})

    # 2. Simulate listed option strikes (50-pt spacing from 23500 to 25500)
    all_syms = []
    for strike in range(23500, 25550, 50):
        all_syms.append(f"NSE:NIFTY25909{strike}CE")
        all_syms.append(f"NSE:NIFTY25909{strike}PE")

    # 3. Test dynamic ATM contract selection
    targets = select_atm_contracts(spot_window, all_syms, width(
        yaml.safe_load((config.ROOT_DIR/'configs/global.yaml').read_text()),'NIFTY50'))
    unique_strikes = sorted({s for _, s, _ in targets})
    print(f"Spot range: {closes.min():.1f} -> {closes.max():.1f}")
    print(f"Selected {len(targets)} contracts ({len(unique_strikes)} strikes): {unique_strikes[0]:.0f} to {unique_strikes[-1]:.0f}")

    # 4. Build synthetic 1m option rows & compare CSV vs Parquet (Zstd) size
    rows = []
    for sym, strike, opt_type in targets:
        n = len(times)
        rows.append(pd.DataFrame({
            "timestamp": times,
            "open": rng.uniform(10, 500, n),
            "high": rng.uniform(10, 500, n),
            "low": rng.uniform(10, 500, n),
            "close": rng.uniform(10, 500, n),
            "volume": rng.integers(100, 50000, n),
            "open_interest": rng.integers(1000, 500000, n),
            "iv": rng.uniform(8, 25, n),
            "delta": rng.uniform(-1, 1, n),
            "gamma": rng.uniform(0, 0.01, n),
            "theta": rng.uniform(-50, 0, n),
            "vega": rng.uniform(0, 20, n),
            "symbol": sym,
            "strike": strike,
            "option_type": opt_type,
        }))
    df = pd.concat(rows, ignore_index=True)

    test_dir = config.STATE_DIR / "dry_run_tmp"
    test_dir.mkdir(parents=True, exist_ok=True)
    parquet_path = test_dir / "expiry=mock.parquet"
    df.to_parquet(parquet_path, index=False, compression="zstd")

    pq_mb = parquet_path.stat().st_size / (1024 * 1024)
    print(f"Mock expiry: {len(df):,} rows -> {pq_mb:.2f} MB Parquet (Zstd)")
    print(f"Rough 5-yr single-index estimate (260 expiries): ~{(pq_mb * 260) / 1024:.2f} GB")

    # Clean up temp file
    parquet_path.unlink()
    test_dir.rmdir()

if __name__ == "__main__":
    main()
