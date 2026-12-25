import argparse
import json
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
import pandas as pd
from fyers_apiv3 import fyersModel
if __package__:
    from . import config
    from .fetch_common import deduplicate, paced_call, MarketClient, Limiter, require_plan, Fatal
else:
    import config
    from fetch_common import deduplicate, paced_call, MarketClient, Limiter, require_plan, Fatal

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

def today_ist() -> date:
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


def get_chunks(years_back: int, chunk_days: int):
    end = today_ist()
    start = end - timedelta(days=365 * years_back)
    chunks = []
    # Align to a fixed grid so only the newest partial chunk grows daily.
    anchor = date(2000, 1, 1)
    cur = start - timedelta(days=(start - anchor).days % chunk_days)
    while cur <= end:
        nxt = min(cur + timedelta(days=chunk_days - 1), end)
        chunks.append((cur.isoformat(), nxt.isoformat()))
        cur = nxt + timedelta(days=1)
    return chunks

def fetch_symbol(fyers, conn, name: str, fyers_symbol: str, out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "spot_1m.parquet"
    today = today_ist().isoformat()
    chunks = get_chunks(config.YEARS_BACK, config.CHUNK_DAYS)
    all_frames = []
    pending = []

    if out_file.exists():
        all_frames.append(pd.read_parquet(out_file))

    saved = all_frames[0].timestamp.dt.strftime('%Y-%m-%d') if all_frames else pd.Series(dtype=str)
    failed = False
    for r_from, r_to in chunks:
        done = conn.execute(
            "SELECT rows FROM spot_chunks WHERE symbol=? AND range_from=? AND range_to=?",
            (fyers_symbol, r_from, r_to),
        ).fetchone()
        if done and r_to < today and (done[0] == 0 or saved.between(r_from,r_to).sum() >= done[0]):
            continue

        if done and r_to < today:
            print(f'[{name}] CHECKPOINT_ROWS_MISSING {r_from} {r_to}')
        payload = {
            "symbol": fyers_symbol,
            "resolution": "1",
            "date_format": "1",
            "range_from": r_from,
            "range_to": r_to,
            "cont_flag": "1",
        }
        resp = paced_call(fyers.history, payload)

        if resp.get("s") == "ok" and resp.get("candles"):
            df = pd.DataFrame(
                resp["candles"],
                columns=["timestamp", "open", "high", "low", "close", "volume"],
            )
            df["timestamp"] = pd.to_datetime(df["timestamp"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
            all_frames.append(df)
            pending.append((fyers_symbol, r_from, r_to, len(df)))
            print(f"[{name}] {r_from} -> {r_to}: {len(df)} rows")
        elif resp.get("s") == "no_data" or (resp.get("s") == "ok" and resp.get("candles") == []):
            pending.append((fyers_symbol, r_from, r_to, 0))
            print(f"[{name}] {r_from} -> {r_to}: no_data")
        else:
            print(f"[{name}] ERROR {r_from} -> {r_to}: {resp}")
            failed = True
            break

    if pending and all_frames:
        merged = (
            deduplicate(pd.concat(all_frames, ignore_index=True), ["timestamp"], out_file)
            .sort_values("timestamp")
            .reset_index(drop=True)
        )
        # Publish the complete file before recording any new chunks.
        tmp_file = out_file.with_suffix(".parquet.tmp")
        try:
            merged.to_parquet(tmp_file, index=False, compression="zstd")
            tmp_file.replace(out_file)
        finally:
            tmp_file.unlink(missing_ok=True)
        print(f"[{name}] Saved {len(merged):,} total rows -> {out_file}")

    # Publish growing chunks even though they must be requested again.
    pending = [row for row in pending if row[2] < today]
    if pending:
        with conn:
            conn.executemany(
                "INSERT OR REPLACE INTO spot_chunks VALUES (?, ?, ?, ?)", pending
            )

    return not failed


def main():
    if not config.CLIENT_ID.strip() or not config.ACCESS_TOKEN.strip():
        raise RuntimeError("Set FYERS_CLIENT_ID and FYERS_ACCESS_TOKEN before running.")
    parser = argparse.ArgumentParser()
    parser.add_argument('--only-bucket', choices=SYMBOLS)
    args = parser.parse_args()
    require_plan(config.FYERS_PLAN,options=False)
    limiter = Limiter(config.STATE_DIR/'requests.sqlite',config.FYERS_PLAN,config.RATE_BUFFER)
    sdk = fyersModel.FyersModel(
        client_id=config.CLIENT_ID,
        token=config.ACCESS_TOKEN,
        is_async=False,
        log_path="",
    )
    fyers = MarketClient(sdk,limiter)
    failed = []
    conn = init_db()
    try:
        for name, (sym, out_dir) in SYMBOLS.items():
            if args.only_bucket and args.only_bucket != name:
                continue
            try:
                if not fetch_symbol(fyers, conn, name, sym, out_dir):
                    failed.append(name)
            except Fatal:
                raise
            except Exception as exc:
                print(f'[{name}] SYMBOL_ERROR {type(exc).__name__}')
                failed.append(name)
    finally:
        conn.close()
    print('FAILED_SYMBOLS', failed)
    if failed:
        raise SystemExit(1)

if __name__ == "__main__":
    main()
