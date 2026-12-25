import argparse
import csv
import io
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

URL = "https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/csv,text/plain,*/*",
}
ROOT_DIR = Path(__file__).resolve().parent.parent


def parse_positive_int(raw: str) -> int | None:
    text = raw.strip().replace(",", "")
    if not text or not text.isdigit():
        return None
    val = int(text)
    return val if val > 0 else None


def load_lot_rows(text: str) -> tuple[list[str], dict[str, dict[str, int]]]:
    reader = csv.reader(io.StringIO(text))
    header = None
    month_cols: list[tuple[int, str]] = []
    sym_idx = None
    lots: dict[str, dict[str, int]] = {}

    for raw_row in reader:
        row = [cell.strip() for cell in raw_row]
        if not any(row):
            continue
        upper = [cell.upper() for cell in row]
        if header is None and "UNDERLYING" in upper and "SYMBOL" in upper:
            header = upper
            sym_idx = upper.index("SYMBOL")
            month_cols = [(i, col) for i, col in enumerate(header) if i > sym_idx and col]
            continue
        if header is None or len(row) <= sym_idx:
            continue
        sym = row[sym_idx].upper()
        if not sym or sym == "SYMBOL":
            continue
        by_month: dict[str, int] = {}
        for idx, col in month_cols:
            if idx < len(row):
                val = parse_positive_int(row[idx])
                if val is not None:
                    by_month[col] = val
        if by_month:
            lots[sym] = by_month

    if header is None or not month_cols:
        raise SystemExit("Could not find UNDERLYING/SYMBOL header row and month columns in CSV.")
    return [col for _, col in month_cols], lots


def main():
    parser = argparse.ArgumentParser(description="Fetch and inspect NSE fo_mktlots.csv.")
    parser.add_argument("--file", type=Path, help="Read a local fo_mktlots.csv instead of HTTP.")
    args = parser.parse_args()

    ref_dir = ROOT_DIR / "reference"
    ref_dir.mkdir(parents=True, exist_ok=True)
    today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()

    if args.file:
        text = args.file.read_text(encoding="utf-8-sig")
        source = str(args.file)
    else:
        resp = requests.get(URL, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        text = resp.content.decode("utf-8-sig")
        snap = ref_dir / f"fo_mktlots_{today_ist}.csv"
        snap.write_text(text, encoding="utf-8")
        source = f"{URL} -> saved {snap.relative_to(ROOT_DIR)}"

    months, lots = load_lot_rows(text)
    print(f"Source: {source}")
    print(f"Parsed {len(lots)} symbols across {len(months)} month columns ({months[0]} .. {months[-1]})")

    for idx_sym in ("NIFTY", "BANKNIFTY"):
        if idx_sym in lots:
            unique_vals = sorted(set(lots[idx_sym].values()))
            print(f"Index check {idx_sym}: unique={unique_vals} -> {dict(list(lots[idx_sym].items())[:4])}")

    with open(ROOT_DIR / "symbols.json", encoding="utf-8") as f:
        symbols = json.load(f)

    stock_tickers = sorted(k for k in symbols if k not in ("NIFTY50", "BANKNIFTY"))
    matched: dict[str, int] = {}
    missing: list[str] = []
    revisions: list[tuple[str, dict[str, int]]] = []

    for ticker in stock_tickers:
        key = ticker.upper()
        if key not in lots:
            missing.append(ticker)
            continue
        by_month = lots[key]
        first_col = next(col for col in months if col in by_month)
        matched[ticker] = by_month[first_col]
        if len(set(by_month.values())) > 1:
            revisions.append((ticker, by_month))

    print(f"\nStocks matched: {len(matched)} / {len(stock_tickers)}")
    if missing:
        print(f"MISSING ({len(missing)}): {missing}")
    if revisions:
        print(f"CROSS-MONTH LOT DIFFERENCES ({len(revisions)}):")
        for ticker, by_month in revisions:
            print(f"  {ticker}: {by_month}")

    out_yaml = ref_dir / "stock_lot_sizes_snapshot.yaml"
    lines = [
        f"# Snapshot from fo_mktlots.csv ({today_ist} IST). Front-month lot sizes ONLY.",
        "# NOT historical 2022-2026 lot revisions.",
        "stock_lot_sizes:",
    ]
    for ticker, size in matched.items():
        lines.append(f"  '{ticker}': {size}")
    out_yaml.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nWrote {out_yaml.relative_to(ROOT_DIR)}")


if __name__ == "__main__":
    main()
