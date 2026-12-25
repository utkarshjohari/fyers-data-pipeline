import argparse
import csv
import json
import re
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Dict, List, Set, Tuple

import pandas as pd
from fyers_apiv3 import fyersModel
if __package__:
    from .actions import converted, load_actions, forwards, INDICES, width
    from . import config
    from .fetch_common import deduplicate, paced_call, MarketClient, Limiter, require_plan, Fatal
else:
    from actions import converted, load_actions, forwards, INDICES, width
    import config
    from fetch_common import deduplicate, paced_call, MarketClient, Limiter, require_plan, Fatal

def load_buckets():
    with open(config.ROOT_DIR / "symbols.json") as f:
        raw = json.load(f)
    return {k: (v["fyers"], config.DATA_DIR / v["bucket"]) for k, v in raw.items()}

BUCKETS = load_buckets()

STRIKE_RE = re.compile(r"\d{2}(?:[A-Z]{3}|[1-9OND]\d{2})(\d+(?:\.\d+)?)(CE|PE)$")


def init_db() -> sqlite3.Connection:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.CHECKPOINT_DB)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS option_expiries (
            underlying TEXT,
            expiry_date TEXT,
            contracts_fetched INTEGER,
            rows INTEGER,
            PRIMARY KEY (underlying, expiry_date)
        )
        """
    )
    columns = {row[1] for row in conn.execute("PRAGMA table_info(option_expiries)")}
    if "status" not in columns:
        # Legacy checkpoints cannot prove completeness. Reconcile against saved symbols.
        with conn:
            conn.execute("BEGIN")
            conn.execute("""
                ALTER TABLE option_expiries ADD COLUMN status TEXT NOT NULL DEFAULT 'error'
                CHECK (status IN ('complete', 'partial_error', 'error', 'no_data_only'))
            """)
            conn.execute("UPDATE option_expiries SET status='partial_error' WHERE rows > 0")
    if "window_start" not in columns:
        with conn:
            conn.execute("ALTER TABLE option_expiries ADD COLUMN window_start TEXT")
    conn.execute("""CREATE TABLE IF NOT EXISTS contract_windows (
        underlying TEXT, expiry TEXT, symbol TEXT, window_start TEXT, status TEXT,
        PRIMARY KEY (underlying, expiry, symbol))""")
    if "radius" not in columns:
        conn.execute("ALTER TABLE option_expiries ADD COLUMN radius INTEGER")
    return conn


def log_missing(underlying: str, expiry_date: str, contract: str, reason: str):
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    exists = config.MISSING_CSV.exists()
    with open(config.MISSING_CSV, "a", newline="") as f:
        writer = csv.writer(f)
        if not exists:
            writer.writerow(["underlying", "expiry_date", "contract", "reason"])
        writer.writerow([underlying, expiry_date, contract, reason])


def option_list(resp: dict, field: str) -> List[str]:
    node = resp
    for key in ("data", field, "options"):
        if not isinstance(node, dict):
            return []
        node = node.get(key)
    return [item for item in node if isinstance(item, str)] if isinstance(node, list) else []


def fetch_expiry_dates(fyers, symbol: str, years_back: int) -> List[str]:
    """Pulls actual historical options expiry dates in 360-day chunks (under Fyers' 366-day cap)."""
    end = datetime.now(ZoneInfo("Asia/Kolkata")).date() - timedelta(days=1)  # expired only
    start = end - timedelta(days=365 * years_back)
    expiries: Set[str] = set()

    cur = start
    while cur <= end:
        nxt = min(cur + timedelta(days=359), end)
        payload = {
            "symbol": symbol,
            "range_from": cur.isoformat(),
            "range_to": nxt.isoformat(),
            "date_format": "1",
        }
        resp = paced_call(fyers.expiry_dates, payload)
        if resp.get("s") == "ok":
            opts = option_list(resp, "expiry_dates")
            for item in opts:
                try:
                    expiries.add(date.fromisoformat(item).isoformat())
                except ValueError:
                    print(f"[{symbol}] Warning invalid expiry date in {cur}->{nxt}")
        elif resp.get("s") != "no_data":
            print(f"[{symbol}] Warning fetching expiries {cur}->{nxt}: {resp}")
        cur = nxt + timedelta(days=1)

    return sorted(expiries)


def parse_contract(symbol: str) -> Tuple[float, str]:
    """Extracts numeric strike and CE/PE from a Fyers option symbol."""
    m = STRIKE_RE.search(symbol)
    if not m:
        return (None, "")
    return (float(m.group(1)), m.group(2))


def select_atm_contracts(spot_window: pd.DataFrame, all_option_symbols: List[str], strike_range: int, *, name=None, expiry=None, actions=None) -> List[Tuple[str, float, str]]:
    """Finds unique contracts within ATM +/- strike_range across every minute in the expiry window."""
    if spot_window.empty or not all_option_symbols:
        return []

    by_strike: Dict[float, List[Tuple[str, str]]] = {}
    for sym in all_option_symbols:
        strike, opt_type = parse_contract(sym)
        if strike is not None and opt_type in ("CE", "PE"):
            by_strike.setdefault(strike, []).append((sym, opt_type))

    available_strikes = sorted(by_strike.keys())
    if not available_strikes:
        return []

    selected_strikes: Set[float] = set()
    prices = spot_window.set_index("timestamp").close
    if name:
        prices = converted(actions, name, expiry, prices)
    unique_closes = prices.unique()
    for price in unique_closes:
        nearest_idx = min(range(len(available_strikes)), key=lambda i: abs(available_strikes[i] - price))
        lo = max(0, nearest_idx - strike_range)
        hi = min(len(available_strikes) - 1, nearest_idx + strike_range)
        for i in range(lo, hi + 1):
            selected_strikes.add(available_strikes[i])

    selected: List[Tuple[str, float, str]] = []
    for strike in sorted(selected_strikes):
        for sym, opt_type in by_strike[strike]:
            selected.append((sym, strike, opt_type))
    return selected


class ContractAPIError(Exception):
    """A failed contract request, distinct from an empty history."""


def fetch_contract_1m(
    fyers,
    contract_symbol: str,
    strike: float,
    opt_type: str,
    win_start: str,
    win_end: str,
) -> pd.DataFrame:
    """Fetches 1m expired option candles with OI + Greeks using fyers.fno_historical_data."""
    start_dt = datetime.fromisoformat(win_start).date()
    end_dt = datetime.fromisoformat(win_end).date()
    frames = []

    cur = start_dt
    while cur <= end_dt:
        nxt = min(cur + timedelta(days=config.CHUNK_DAYS - 1), end_dt)
        payload = {
            "symbol": contract_symbol,
            "resolution": "1",
            "date_format": "1",
            "range_from": cur.isoformat(),
            "range_to": nxt.isoformat(),
            "include_oi": "1",
            "include_greeks": "1",
        }
        resp = paced_call(fyers.fno_historical_data, payload)
        if resp.get("s") == "ok" and resp.get("candles"):
            cols = resp.get("columns") or [
                "timestamp", "open", "high", "low", "close", "volume",
                "open_interest", "iv", "delta", "gamma", "theta", "vega",
            ]
            df = pd.DataFrame(resp["candles"], columns=cols)
            df["timestamp"] = pd.to_datetime(df["timestamp"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
            df["symbol"] = contract_symbol
            df["strike"] = strike
            df["option_type"] = opt_type
            frames.append(df)
        elif resp.get("s") == "no_data":
            pass
        else:
            code = resp.get("code", "unknown")
            message = resp.get("message") or resp.get("msg") or str(resp)
            raise ContractAPIError(f"api_error:{code}: {message}")
        cur = nxt + timedelta(days=1)

    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def save_expiry(frames, out_file):
    merged = (
        deduplicate(pd.concat(frames, ignore_index=True), ["timestamp", "symbol"], out_file)
        .sort_values(["option_type", "strike", "timestamp"])
        .reset_index(drop=True)
    )
    with NamedTemporaryFile(dir=out_file.parent, delete=False) as tmp:
        temp_path = Path(tmp.name)
    try:
        merged.to_parquet(temp_path, index=False, compression="zstd", engine="pyarrow", row_group_size=8192)
        temp_path.replace(out_file)
    finally:
        temp_path.unlink(missing_ok=True)
    return merged["symbol"].nunique(), len(merged)


def run_bucket(fyers, conn: sqlite3.Connection, name: str, underlying: str,
               bucket_dir: Path, retry_no_data=False, max_expiries=None,
               monthly_lookback_days=config.MONTHLY_LOOKBACK_DAYS) -> int:
    spot_file = bucket_dir / "spot_1m.parquet"
    if not spot_file.exists():
        print(f"[{name}] Skipping — {spot_file} not found. Run fetch_spot.py first.")
        return 0

    import yaml
    actions = load_actions()
    settings = yaml.safe_load((config.ROOT_DIR/'configs/global.yaml').read_text())
    radius = width(settings,name)
    spot = pd.read_parquet(spot_file)
    spot["date_str"] = spot["timestamp"].dt.strftime("%Y-%m-%d")

    options_dir = bucket_dir / "options"
    options_dir.mkdir(parents=True, exist_ok=True)

    expiries = fetch_expiry_dates(fyers, underlying, config.YEARS_BACK)
    print(f"[{name}] Found {len(expiries)} expired options expiry dates.")

    # Use the last listed expiry only for download coverage. A partial
    # current month may be missing later weeklies, so wait for month end.
    current_month = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m")
    monthlies = {e[:7]: e for e in expiries if e[:7] < current_month}
    attempted = 0
    skip = {"complete"} if retry_no_data else {"complete", "no_data_only"}
    prev_expiry = None
    for expiry in expiries:
        if max_expiries is not None and attempted >= max_expiries:
            break
        checkpoint = conn.execute(
            "SELECT status, window_start, radius FROM option_expiries WHERE underlying=? AND expiry_date=?",
            (underlying, expiry),
        ).fetchone()
        # Nearest weekly window: day after previous expiry through current expiry
        if prev_expiry:
            win_start = (datetime.fromisoformat(prev_expiry).date() + timedelta(days=1)).isoformat()
        else:
            win_start = (datetime.fromisoformat(expiry).date() - timedelta(days=7)).isoformat()
        weekly = date.fromisoformat(expiry) - timedelta(days=config.WEEKLY_LOOKBACK_DAYS)
        win_start = min(win_start, weekly.isoformat())
        monthly_only = name != "NIFTY50" and (name != "BANKNIFTY" or expiry >= "2024-11-20")
        if monthly_only or monthlies.get(expiry[:7]) == expiry:
            start = datetime.fromisoformat(expiry).date() - timedelta(days=monthly_lookback_days)
            win_start = min(win_start, start.isoformat())
        windows = {sym:(start,state) for sym,start,state in conn.execute(
            "SELECT symbol,window_start,status FROM contract_windows WHERE underlying=? AND expiry=?",
            (underlying,expiry))}
        covered = (checkpoint[1] if checkpoint else None) or max(
            (start for start,_ in windows.values()), default=expiry)
        expanding = win_start < covered
        if checkpoint and checkpoint[0] in skip and not expanding and (checkpoint[2] or 0) >= radius:
            prev_expiry = expiry
            continue
        win_end = expiry

        spot_window = spot[(spot["date_str"] >= win_start) & (spot["date_str"] <= win_end)]
        if spot_window.empty:
            prev_expiry = expiry
            continue

        attempted += 1
        out_file = options_dir / f"expiry={expiry}.parquet"
        expiry_frames = []
        saved = set()
        if out_file.exists():
            existing = pd.read_parquet(out_file)
            if not existing.empty:
                expiry_frames.append(existing)
                saved.update(existing["symbol"])
        updates = []

        contracts_resp = paced_call(
            fyers.history_underlying_symbols,
            {"symbol": underlying, "expiry_date": expiry},
        )
        has_errors = contracts_resp.get("s") != "ok"
        targets = []
        if has_errors:
            log_missing(underlying, expiry, "ALL", f"contracts_error:{contracts_resp.get('code')}")
        else:
            symbols = option_list(contracts_resp, "contracts")
            targets = select_atm_contracts(spot_window, symbols, radius,
                                           name=name, expiry=expiry, actions=actions)

        for sym, strike, opt_type in dict.fromkeys(targets):
            if sym in windows and windows[sym][0] <= win_start:
                state = windows[sym][1]
                if (state == 'saved' and sym in saved) or (state == 'no_data' and not retry_no_data):
                    continue
            try:
                df = fetch_contract_1m(
                    fyers, sym, strike, opt_type, win_start, win_end
                )
            except ContractAPIError as exc:
                has_errors = True
                log_missing(underlying, expiry, sym, str(exc))
                continue
            updates.append((underlying,expiry,sym,win_start,'no_data' if df.empty else 'saved'))
            if df.empty:
                log_missing(underlying, expiry, sym, "no_data")
            else:
                expiry_frames.append(df)

        if expiry_frames:
            bars = pd.concat(expiry_frames).drop_duplicates(['symbol','timestamp'],keep='last')
            estimates = forwards(bars.set_index('timestamp'))
            ref = converted(actions,name,expiry,spot_window.set_index('timestamp').close)
            deviation = (estimates / ref.reindex(estimates.index) - 1).abs().dropna()
            threshold = settings['parity_threshold']['index' if name in INDICES else 'stock']
            if deviation.empty:
                print(f'WARNING PARITY_CHECK_UNAVAILABLE {name} {expiry}')
                log_missing(underlying, expiry, 'ALL', 'PARITY_CHECK_UNAVAILABLE')
            elif deviation.max() > threshold:
                log_missing(underlying, expiry, 'ALL', 'CORP_ACTION_MISMATCH')
                raise RuntimeError(f'CORP_ACTION_MISMATCH {name} {expiry} {deviation.idxmax()}')
        count, total_rows = save_expiry(expiry_frames, out_file) if expiry_frames else (0, 0)
        if has_errors:
            status = "partial_error" if count else "error"
        else:
            status = "complete" if count else "no_data_only"

        with conn:
            conn.executemany("INSERT OR REPLACE INTO contract_windows VALUES (?,?,?,?,?)",updates)
            conn.execute(
                """INSERT OR REPLACE INTO option_expiries
                   (underlying, expiry_date, contracts_fetched, rows, status, window_start, radius)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (underlying, expiry, count, total_rows, status, covered if has_errors else min(covered,win_start),radius),
            )
        print(f"[{name}] expiry={expiry} {status}: {count} contracts, {total_rows:,} rows")
        prev_expiry = expiry
    return attempted


def main():
    parser = argparse.ArgumentParser(description="Download expired options.")
    parser.add_argument("--retry-no-data", action="store_true", help="Retry no_data_only expiries")
    parser.add_argument("--only-bucket", choices=BUCKETS, metavar="NAME")
    parser.add_argument("--max-expiries", type=int, help="Limit expiry attempts across all buckets")
    parser.add_argument("--monthly-lookback-days", type=int, default=config.MONTHLY_LOOKBACK_DAYS,
                        help="Minimum calendar days before monthly expiry (default %(default)s, "
                             "0 disables overlap). More history increases API and disk usage.")
    args = parser.parse_args()
    if args.monthly_lookback_days < 0:
        parser.error("--monthly-lookback-days must be nonnegative")
    remaining = args.max_expiries
    if remaining is not None and remaining < 1:
        parser.error("--max-expiries must be positive")

    if not config.CLIENT_ID.strip() or not config.ACCESS_TOKEN.strip():
        raise RuntimeError("Set FYERS_CLIENT_ID and FYERS_ACCESS_TOKEN in .env before running.")

    require_plan(config.FYERS_PLAN,options=True)
    limiter = Limiter(config.STATE_DIR/'requests.sqlite',config.FYERS_PLAN,config.RATE_BUFFER)
    sdk = fyersModel.FyersModel(
        client_id=config.CLIENT_ID,
        token=config.ACCESS_TOKEN,
        is_async=False,
        log_path="",
    )

    fyers = MarketClient(sdk,limiter)
    conn = init_db()
    try:
        for name, (underlying, bucket_dir) in BUCKETS.items():
            if args.only_bucket and name != args.only_bucket:
                continue
            attempted = run_bucket(fyers, conn, name, underlying, bucket_dir,
                                   args.retry_no_data, remaining, args.monthly_lookback_days)
            if remaining is not None:
                remaining -= attempted
                if remaining == 0:
                    break
    finally:
        conn.close()


if __name__ == "__main__":
    main()
