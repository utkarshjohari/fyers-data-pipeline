import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pandas as pd
from fyers_apiv3 import fyersModel
import config

def load_symbols():
    with open(config.ROOT_DIR / "symbols.json") as f:
        raw = json.load(f)
    return {k: (v["fyers"], config.DATA_DIR / v["bucket"]) for k, v in raw.items()}

SYMBOLS = load_symbols()

def init_db():
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.CHECKPOINT_DB)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS spot_chunks (
            symbol TEXT,
            range_from TEXT,
            range_to TEXT,
            rows INTEGER,
            PRIMARY KEY (symbol, range_from, range_to)
        )
        """
    )
    conn.commit()
    return conn

def get_chunks(years_back: int, chunk_days: int):
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=365 * years_back)
    chunks = []
    cur = start
    while cur <= end:
        nxt = min(cur + timedelta(days=chunk_days - 1), end)
        chunks.append((cur.isoformat(), nxt.isoformat()))
        cur = nxt + timedelta(days=1)
    return chunks

def fetch_symbol(fyers, conn, name: str, fyers_symbol: str, out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "spot_1m.parquet"
    chunks = get_chunks(config.YEARS_BACK, config.CHUNK_DAYS)
    all_frames = []

    if out_file.exists():
        all_frames.append(pd.read_parquet(out_file))

    min_interval = 1.0 / config.MAX_REQ_PER_SEC
    for r_from, r_to in chunks:
        done = conn.execute(
            "SELECT 1 FROM spot_chunks WHERE symbol=? AND range_from=? AND range_to=?",
            (fyers_symbol, r_from, r_to),
        ).fetchone()
        if done:
            continue

        payload = {
            "symbol": fyers_symbol,
            "resolution": "1",
            "date_format": "1",
            "range_from": r_from,
            "range_to": r_to,
            "cont_flag": "1",
        }
        t0 = time.time()
        resp = fyers.history(data=payload)
        elapsed = time.time() - t0
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed)

        if resp.get("s") == "ok" and resp.get("candles"):
            df = pd.DataFrame(
                resp["candles"],
                columns=["timestamp", "open", "high", "low", "close", "volume"],
            )
            df["timestamp"] = pd.to_datetime(df["timestamp"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
            all_frames.append(df)
            conn.execute(
                "INSERT OR REPLACE INTO spot_chunks VALUES (?, ?, ?, ?)",
                (fyers_symbol, r_from, r_to, len(df)),
            )
            conn.commit()
            print(f"[{name}] {r_from} -> {r_to}: {len(df)} rows")
        elif resp.get("s") == "no_data":
            conn.execute(
                "INSERT OR REPLACE INTO spot_chunks VALUES (?, ?, ?, ?)",
                (fyers_symbol, r_from, r_to, 0),
            )
            conn.commit()
            print(f"[{name}] {r_from} -> {r_to}: no_data")
        else:
            print(f"[{name}] ERROR {r_from} -> {r_to}: {resp}")
            break

    if all_frames:
        merged = (
            pd.concat(all_frames, ignore_index=True)
            .drop_duplicates(subset=["timestamp"])
            .sort_values("timestamp")
            .reset_index(drop=True)
        )
        merged.to_parquet(out_file, index=False, compression="zstd")
        print(f"[{name}] Saved {len(merged):,} total rows -> {out_file}")

def main():
    fyers = fyersModel.FyersModel(
        client_id=config.CLIENT_ID,
        token=config.ACCESS_TOKEN,
        is_async=False,
        log_path="",
    )
    conn = init_db()
    try:
        for name, (sym, out_dir) in SYMBOLS.items():
            fetch_symbol(fyers, conn, name, sym, out_dir)
    finally:
        conn.close()

if __name__ == "__main__":
    main()
