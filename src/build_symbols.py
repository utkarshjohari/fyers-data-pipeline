import csv
import io
import json
import requests
import config

NSE_NIFTY50_CSV = "https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv"
HEADERS = {"User-Agent": "Mozilla/5.0"}

def main():
    symbols = {
        "NIFTY50": {"fyers": "NSE:NIFTY50-INDEX", "bucket": "NIFTY50"},
        "BANKNIFTY": {"fyers": "NSE:NIFTYBANK-INDEX", "bucket": "BANKNIFTY"},
    }

    resp = requests.get(NSE_NIFTY50_CSV, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    reader = csv.DictReader(io.StringIO(resp.text))

    count = 0
    for row in reader:
        ticker = (row.get("Symbol") or "").strip()
        if not ticker or ticker in symbols:
            raise SystemExit("Invalid CSV: blank, duplicate, or reserved ticker.")
        symbols[ticker] = {
            "fyers": f"NSE:{ticker}-EQ",
            "bucket": f"stocks/{ticker}",
        }
        count += 1

    if count != 50:
        raise SystemExit(f"Expected 50 unique stock tickers, received {count}.")

    out_path = config.ROOT_DIR / "symbols.json"
    with open(out_path, "w") as f:
        json.dump(symbols, f, indent=2)

    print(f"Saved {len(symbols)} symbols (2 indices + {count} stocks) -> {out_path}")

if __name__ == "__main__":
    main()
