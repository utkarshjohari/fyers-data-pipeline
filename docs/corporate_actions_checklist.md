# Corporate-action verification before the stock pilot

Review all 50 stock buckets in symbols.json, including predecessor tickers.
Cover the entire spot history through the download date, including actions
after the last tested expiry that may have changed historical spot prices.
The existing RELIANCE row also requires verification.

For each stock, complete all four checks before ticking its box.

1. Search NSE Corporate Actions (Equities) and issuer filings for splits,
   bonuses, rights, dividends, demergers and other reorganizations. Record
   the ex-date separately from the record date. Document negative searches.
2. Find the corresponding NSE/FAOP circular PDFs and amendments. Record
   circular numbers, links, effective dates, strike and lot changes, contracts
   affected, early expiry dates, final settlement and relisting terms.
   Check early terminations even when the underlying has no split or bonus.
3. Reconcile FYERS listings, expiry discovery and liquid parity before and
   after each event with NSE records. Resolve differences before use.
   Record evidence for already-expired and straddling contracts separately.
4. Retain the evidence with the review date. Only enter verified actions in
   reference/corporate_actions.csv. Combine same-ex-date events into ONE row
   per symbol, multiplying applicable ratios. Use factor 1 for demergers.
   Follow the RELIANCE September versus October/November 2024 pilot findings
   for strike_policy and verify the treatment for each straddling contract.
   Escalate events the schema cannot represent.

## Items to verify against official NSE/FAOP PDFs

These are operator-supplied leads. No date, factor or contract treatment
below is certified by this checklist.

| Stock | Candidate date | Event to check | Candidate factor |
|---|---|---|---|
| BAJAJFINSV | 2022-09-13 | 5:1 split and 1:1 bonus | 10 |
| BAJFINANCE | 2025-06-16 | 2:1 split and 4:1 bonus | 10 |
| HDFCBANK | 2025-08-26 | 1:1 bonus | 2 |
| KOTAKBANK | 2026-01-14 | 5:1 split | 5 |
| TATASTEEL | 2022-07-28 | 10:1 split | 10 |
| NESTLEIND | 2024-01-05 | 10:1 split | 10 |
| NESTLEIND | 2025-08-08 | 1:1 bonus | 2 |
| DRREDDY | 2024-10-28 | 5:1 split | 5 |
| SHRIRAMFIN | 2025-01-10 | 5:1 split | 5 |
| POWERGRID | 2023-09-12 | 1:3 bonus | 4/3 ≈ 1.333333 |
| BEL | 2022-09-15 | 2:1 bonus | 3 |
| BSE | 2022-03-21 | 2:1 bonus | 3 |
| BSE | 2025-05-23 | 2:1 bonus | 3 |
| RELIANCE | 2023-07-20 | Jio Financial demerger | 1 |
| ITC | 2025-01-06 | ITC Hotels demerger, check early expiry on 2025-01-03 | 1 |
| TMPV / TATAMOTORS | 2025-10-14 | Record date only, verify demerger ex-date and F&O circular | 1 |
| HINDUNILVR | 2025-12-05 | Kwality Wall's demerger | 1 |

Demerger circulars may expire outstanding contracts early. A factor of 1
does not establish that a contract survived the event.

## Extraordinary dividends

[NSE corporate-action adjustments](https://betanseapi.nseindia.com/static/products-services/equity-derivatives-corporate-actions-adjustments)
include dividends at or above 2% of the underlying market value. Verify
the rule applicable on each date. The strike adjustment subtracts a rupee
amount, K − dividend. A multiplicative price_factor cannot represent this.
Investigate parity alerts on ONGC, IOC, COALINDIA, NTPC, POWERGRID and
other dividend payers against the circulars. Do not force a multiplier.

## Stock review register

- [ ] ADANIENT
- [ ] ADANIPORTS
- [ ] APOLLOHOSP
- [ ] ASIANPAINT
- [ ] AXISBANK
- [ ] BAJAJ-AUTO
- [ ] BAJAJFINSV
- [ ] BAJFINANCE
- [ ] BEL
- [ ] BHARTIARTL
- [ ] BSE
- [ ] CIPLA
- [ ] COALINDIA
- [ ] DRREDDY
- [ ] EICHERMOT
- [ ] ETERNAL
- [ ] GRASIM
- [ ] HCLTECH
- [ ] HDFCBANK
- [ ] HDFCLIFE
- [ ] HINDALCO
- [ ] HINDUNILVR
- [ ] ICICIBANK
- [ ] INDIGO
- [ ] INFY
- [ ] ITC
- [ ] JIOFIN
- [ ] JSWSTEEL
- [ ] KOTAKBANK
- [ ] LT
- [ ] M&M
- [ ] MARUTI
- [ ] MAXHEALTH
- [ ] NESTLEIND
- [ ] NTPC
- [ ] ONGC
- [ ] POWERGRID
- [ ] RELIANCE
- [ ] SBILIFE
- [ ] SBIN
- [ ] SHRIRAMFIN
- [ ] SUNPHARMA
- [ ] TATACONSUM
- [ ] TATASTEEL
- [ ] TCS
- [ ] TECHM
- [ ] TITAN
- [ ] TMPV
- [ ] TRENT
- [ ] ULTRACEMCO
