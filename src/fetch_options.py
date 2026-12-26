import hashlib
import os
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
import yaml
from fyers_apiv3 import fyersModel
if __package__:
    from .actions import converted, load_actions, expiry_parity, width
    from . import config
    from .fetch_common import deduplicate, paced_call, MarketClient, Limiter, require_plan, Fatal, sanitized
else:
    from actions import converted, load_actions, expiry_parity, width
    import config
    from fetch_common import deduplicate, paced_call, MarketClient, Limiter, require_plan, Fatal, sanitized

def load_buckets():
    with open(config.ROOT_DIR / "symbols.json") as f:
        raw = json.load(f)
    return {k: (v["fyers"], config.DATA_DIR / v["bucket"]) for k, v in raw.items()}

BUCKETS = load_buckets()

STRIKE_RE = re.compile(r"\d{2}(?:[A-Z]{3}|[1-9OND]\d{2})(\d+(?:\.\d+)?)(CE|PE)$")


def init_db() -> sqlite3.Connection:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.CHECKPOINT_DB)
    with conn:
        conn.execute('BEGIN IMMEDIATE')
        columns = {r[1] for r in conn.execute('PRAGMA table_info(option_expiries)')}
        if columns and 'action_signature' not in columns:
            conn.execute('ALTER TABLE option_expiries RENAME TO old_expiries')
        conn.execute("""CREATE TABLE IF NOT EXISTS option_expiries (
            underlying TEXT, expiry_date TEXT, contracts_fetched INTEGER, rows INTEGER,
            status TEXT NOT NULL CHECK(status IN
                ('complete','partial_error','error','no_data_only','partial_spot','partial','parity_failed','parity_unavailable')),
            window_start TEXT, radius INTEGER, no_data_contracts INTEGER, action_signature TEXT,
            PRIMARY KEY (underlying, expiry_date))""")
        if columns and 'action_signature' not in columns:
            # Legacy CHECK constraints exclude partial_spot. Force session revalidation.
            start = 'window_start' if 'window_start' in columns else 'NULL'
            radius = 'radius' if 'radius' in columns else 'NULL'
            empty = 'no_data_contracts' if 'no_data_contracts' in columns else 'NULL'
            conn.execute(f"""INSERT INTO option_expiries
                SELECT underlying,expiry_date,contracts_fetched,rows,
                CASE WHEN rows>0 THEN 'partial_error' ELSE 'error' END,
                {start},{radius},{empty},NULL FROM old_expiries""")
            conn.execute('DROP TABLE old_expiries')
    conn.execute("""CREATE TABLE IF NOT EXISTS contract_windows (
        underlying TEXT, expiry TEXT, symbol TEXT, window_start TEXT, status TEXT,
        PRIMARY KEY (underlying, expiry, symbol))""")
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
    try:
        node = resp['data'][field]['options']
        if isinstance(node,list) and all(isinstance(x,str) and x for x in node):
            return node
    except (TypeError,KeyError):
        pass
    raise RuntimeError(f'INVALID_{field.upper()}_RESPONSE')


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
                    raise RuntimeError(f"INVALID_EXPIRY {symbol} {cur} {nxt}")
        elif resp.get("s") != "no_data":
            raise RuntimeError(f"EXPIRY_DISCOVERY_ERROR {symbol} {cur} {nxt}")
        cur = nxt + timedelta(days=1)

    if not expiries:
        raise RuntimeError(f"ZERO_EXPIRIES {symbol}")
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
        if strike is None or strike <= 0:
            raise ValueError(f'INVALID_CONTRACT_SYMBOL {sym}')
        by_strike.setdefault(strike, []).append((sym, opt_type))

    available_strikes = sorted(by_strike.keys())
    if not available_strikes:
        return []

    selected_strikes: Set[float] = set()
    prices = spot_window.set_index("timestamp").close
    if name:
        prices = converted(actions, name, expiry, prices)
    if prices.isna().any() or (prices<=0).any():
        raise ValueError('INVALID_SPOT_PRICE')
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
            cols = resp.get('columns')
            if not isinstance(cols,list) or cols[:6] != [
                    'timestamp','open','high','low','close','volume'] or len(set(cols)) != len(cols):
                raise ContractAPIError('INVALID_CANDLE_COLUMNS')
            df = pd.DataFrame(resp["candles"], columns=cols)
            df["timestamp"] = pd.to_datetime(df["timestamp"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
            df["symbol"] = contract_symbol
            df["strike"] = strike
            df["option_type"] = opt_type
            frames.append(df)
        elif resp.get("s") == "no_data" or (resp.get("s") == "ok" and resp.get("candles") == []):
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
        os.replace(temp_path,out_file)
    finally:
        temp_path.unlink(missing_ok=True)
    return merged["symbol"].nunique(), len(merged)


def run_bucket(fyers, conn: sqlite3.Connection, name: str, underlying: str,
               bucket_dir: Path, retry_no_data=False, max_expiries=None,
               monthly_lookback_days=config.MONTHLY_LOOKBACK_DAYS, from_date=None, to_date=None,
               allow_parity_fetch=False) -> int:
    spot_file = bucket_dir / "spot_1m.parquet"
    if not spot_file.exists():
        raise RuntimeError(f"SPOT_FILE_MISSING {name}")

    actions = load_actions()
    signature = hashlib.sha256(json.dumps(actions.get(name,{}),sort_keys=True).encode()).hexdigest()
    settings = yaml.safe_load((config.ROOT_DIR/'configs/global.yaml').read_text())
    radius = width(settings,name)
    spot = pd.read_parquet(spot_file)
    spot["date_str"] = spot["timestamp"].dt.strftime("%Y-%m-%d")

    options_dir = bucket_dir / "options"
    options_dir.mkdir(parents=True, exist_ok=True)

    expiries = fetch_expiry_dates(fyers, underlying, config.YEARS_BACK)
    if not expiries:
        raise RuntimeError(f"ZERO_EXPIRIES {name}")
    config.REFERENCE_DIR.mkdir(parents=True,exist_ok=True)
    destination = config.REFERENCE_DIR / f'expiries_{name}.csv'
    with NamedTemporaryFile(dir=destination.parent,delete=False,mode='w') as tmp:
        pd.DataFrame({'expiry':expiries}).to_csv(tmp,index=False)
    Path(tmp.name).replace(destination)
    print(f"[{name}] Found {len(expiries)} expired options expiry dates.")

    # Use the last listed expiry only for download coverage. A partial
    # current month may be missing later weeklies, so wait for month end.
    current_month = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m")
    monthlies = {e[:7]: e for e in expiries if e[:7] < current_month}
    attempted = 0
    if not any((not from_date or e>=from_date) and (not to_date or e<=to_date) for e in expiries):
        raise RuntimeError(f'ZERO_EXPIRIES_IN_RANGE {name}')
    skip = {'complete','no_data_only','parity_unavailable'}
    def process_expiry(expiry, prev_expiry):
        checkpoint = conn.execute(
            "SELECT status, window_start, radius, action_signature FROM option_expiries WHERE underlying=? AND expiry_date=?",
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
        if win_start < config.MIN_HISTORY_DATE:
            print(name,expiry,'LOOKBACK_CLAMPED',win_start,'->',config.MIN_HISTORY_DATE)
            win_start = config.MIN_HISTORY_DATE
        windows = {sym:(start,state) for sym,start,state in conn.execute(
            "SELECT symbol,window_start,status FROM contract_windows WHERE underlying=? AND expiry=?",
            (underlying,expiry))}
        covered = (checkpoint[1] if checkpoint else None) or max(
            (start for start,_ in windows.values()), default=expiry)
        expanding = win_start < covered
        win_end = expiry
        out_file = options_dir / f"expiry={expiry}.parquet"
        spot_window = spot[spot.date_str.between(win_start,win_end)]
        expected = config.expected_sessions(win_start,win_end,settings['holidays'])
        missing = expected - set(spot_window.date_str)
        if missing:
            log_missing(underlying,expiry,'ALL','PARTIAL_SPOT '+','.join(sorted(missing)))
        if checkpoint and checkpoint[3] != signature:
            print(name,expiry,'ACTION_SIGNATURE_CHANGED')
            checkpoint = None
        if checkpoint and checkpoint[0]=='parity_failed' and not allow_parity_fetch and not expanding:
            print(name,expiry,'PARITY_FAILED_EXPIRY')
            return 0
        if (not missing and checkpoint and checkpoint[0] in skip and not expanding
                and (checkpoint[2] or 0) >= radius
                and (checkpoint[0]=='no_data_only' or out_file.exists()) and not retry_no_data):
            print(f'[{name}] {expiry} CHECKPOINT_REUSED {checkpoint[0]}')
            return 0
        if spot_window.empty:
            with conn:
                conn.execute("""INSERT INTO option_expiries VALUES (?,?,0,0,'partial_spot',?,?,0,?)
                    ON CONFLICT(underlying,expiry_date) DO UPDATE SET status='partial_spot'""",
                    (underlying,expiry,win_start,radius,signature))
            print(f'[{name}] {expiry} partial_spot NO_SPOT_ROWS')
            return 1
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
            try:
                targets = select_atm_contracts(spot_window, symbols, radius,
                                               name=name, expiry=expiry, actions=actions)
            except ValueError as exc:
                log_missing(underlying,expiry,'ALL',str(exc))
                raise

        ref = converted(actions,name,expiry,spot_window.set_index('timestamp').close)
        if targets and not allow_parity_fetch:
            strikes = [parse_contract(sym)[0] for sym in symbols]
            if ref.max() < min(strikes) or ref.min() > max(strikes):
                reason = (f'SPOT_OUTSIDE_STRIKES strikes={min(strikes)}..{max(strikes)} '
                          f'spot={ref.min()}..{ref.max()}')
                with conn:
                    conn.execute('''INSERT INTO option_expiries VALUES (?,?,?,?,'parity_failed',?,?,0,?)
                        ON CONFLICT(underlying,expiry_date) DO UPDATE SET status='parity_failed',
                        action_signature=excluded.action_signature,window_start=excluded.window_start''',
                        (underlying,expiry,len(saved),sum(map(len,expiry_frames)),win_start,radius,signature))
                log_missing(underlying,expiry,'ALL',reason)
                print(name,expiry,reason)
                return 1
        if not targets and not has_errors:
            log_missing(underlying,expiry,'ALL','NO_VALID_CONTRACTS')
            has_errors = True
        no_data = 0
        def publish(progress):
            count, total_rows = save_expiry(expiry_frames, out_file) if expiry_frames else (0, 0)
            with conn:
                conn.executemany("INSERT OR REPLACE INTO contract_windows VALUES (?,?,?,?,?)",progress)
                conn.execute(
                    """INSERT OR REPLACE INTO option_expiries
                       (underlying, expiry_date, contracts_fetched, rows, status, window_start, radius, no_data_contracts, action_signature)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (underlying, expiry, count, total_rows, 'partial', win_start,radius,no_data,signature),
                )
            return count,total_rows

        for sym, strike, opt_type in dict.fromkeys(targets):
            if sym in windows and windows[sym][0] <= win_start:
                state = windows[sym][1]
                if state == 'no_data' and not retry_no_data:
                    no_data += 1
                    continue
                if state == 'saved' and sym in saved:
                    continue
            try:
                df = fetch_contract_1m(
                    fyers, sym, strike, opt_type, win_start, win_end
                )
            except Fatal as exc:
                try:
                    publish([row for row in updates if row[-1]=='saved'])
                except Exception as save_error:
                    raise Fatal(f'{exc} PARTIAL_SAVE_FAILED {type(save_error).__name__}') from save_error
                log_missing(underlying,expiry,sym,f'FATAL {sanitized(str(exc))}')
                raise
            except Exception as exc:
                has_errors = True
                reason = f'{type(exc).__name__} {sanitized(str(exc))}'
                log_missing(underlying, expiry, sym, reason)
                print(name,expiry,sym,reason)
                continue
            updates.append((underlying,expiry,sym,win_start,'no_data' if df.empty else 'saved'))
            if df.empty:
                no_data += 1
                log_missing(underlying, expiry, sym, "no_data")
            else:
                expiry_frames.append(df)

        count,total_rows = publish(updates)
        if missing:
            status = 'partial_spot'
        elif has_errors:
            status = "partial_error" if count else "error"
        else:
            status = "complete" if count else "no_data_only"

        if count:
            bars = pd.read_parquet(out_file).set_index('timestamp')
            stats = expiry_parity(bars,ref,name,settings)
            print(name,expiry,stats)
            if stats['parity'] != 'OK':
                log_missing(underlying,expiry,'ALL',str(stats))
                if stats['parity']=='CORP_ACTION_MISMATCH':
                    status = 'parity_failed'
                elif status=='complete':
                    status = 'parity_unavailable'
        else:
            log_missing(underlying,expiry,'ALL','PARITY_CHECK_UNAVAILABLE')
        with conn:
            conn.execute('UPDATE option_expiries SET status=? WHERE underlying=? AND expiry_date=?',
                         (status,underlying,expiry))
        print(f"[{name}] expiry={expiry} {status}: {count} contracts, {no_data} no_data, {total_rows:,} rows")
        return 1

    prev_expiry = None
    for expiry in expiries:
        if expiry < config.MIN_HISTORY_DATE:
            print(name,expiry,'BEFORE_MIN_HISTORY_DATE')
            prev_expiry = expiry
            continue
        if (from_date and expiry < from_date) or (to_date and expiry > to_date):
            prev_expiry = expiry
            continue
        if max_expiries is not None and attempted >= max_expiries:
            break
        try:
            attempted += process_expiry(expiry,prev_expiry)
        except Fatal:
            raise
        except Exception as exc:
            attempted += 1
            reason = f'{type(exc).__name__} {sanitized(str(exc))}'
            print(name,expiry,'EXPIRY_ERROR',reason)
            log_missing(underlying,expiry,'ALL',reason)
            with conn:
                conn.execute('''INSERT INTO option_expiries(underlying,expiry_date,status)
                    VALUES (?,?,'error') ON CONFLICT(underlying,expiry_date) DO UPDATE
                    SET status=CASE WHEN option_expiries.rows>0 THEN 'partial_error' ELSE 'error' END''',
                    (underlying,expiry))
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
    parser.add_argument('--from-date',type=date.fromisoformat)
    parser.add_argument('--to-date',type=date.fromisoformat)
    parser.add_argument('--allow-parity-fetch','--retry-parity-failed',action='store_true')
    args = parser.parse_args()
    if args.from_date and args.to_date and args.from_date > args.to_date:
        parser.error('from-date must precede or equal to-date')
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
    failed = []
    buckets = []
    try:
        for name, (underlying, bucket_dir) in BUCKETS.items():
            if args.only_bucket and name != args.only_bucket:
                continue
            try:
                attempted = run_bucket(fyers, conn, name, underlying, bucket_dir,
                                       args.retry_no_data, remaining, args.monthly_lookback_days,
                                       args.from_date and args.from_date.isoformat(),
                                       args.to_date and args.to_date.isoformat(),args.allow_parity_fetch)
            except Fatal:
                raise
            except Exception as exc:
                reason = f'{type(exc).__name__} {sanitized(str(exc))}'
                buckets.append((name,reason))
                log_missing(underlying,'ALL','ALL',reason)
                continue
            incomplete = conn.execute(
                '''SELECT expiry_date,status FROM option_expiries
                   WHERE underlying=? AND expiry_date BETWEEN ? AND ? AND status NOT IN ('complete','parity_unavailable') ''',
                (underlying,max(config.MIN_HISTORY_DATE,str(args.from_date or date.min)),str(args.to_date or date.max))).fetchall()
            failed.extend((name,*row) for row in incomplete)
            if remaining is not None:
                remaining -= attempted
                if remaining == 0:
                    break
    finally:
        conn.close()
    print('FAILED_BUCKETS',buckets)
    print('FAILED_EXPIRIES',failed)
    if failed or buckets:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
