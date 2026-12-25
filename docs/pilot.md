# Phase 1 pilot

Populate reference/corporate_actions.csv from NSE Corporate Actions (Equities)
and NSE F&O circulars for contract adjustments. Use the bucket ticker, ISO ex-date,
split, bonus, rights, other or demerger, and a positive multiplier converting
FYERS adjusted history to traded prices (old traded price / adjusted price).
Use 1 for demergers. Include subsequent actions through the spot download date.
An empty file means no verified adjustments, not evidence of no events.

For dates before an action, contracts expired before the ex-date always use
the multiplier. For expiries on or after it, unadjusted applies the multiplier,
adjusted_by_exchange leaves prices on the adjusted strike basis. Verify the
policy against NSE circulars, FYERS contract listings and liquid parity before
trusting results. In particular compare RELIANCE September 2024 with October
and November around 2024-10-28. Do not infer the policy from the bonus ratio.
Explicitly test each candidate in an isolated pilot directory or clean checkout
with independent checkpoints. Never mix outputs across policy changes.

Parity compares the nearest liquid call-put spread's implied forward to spot.
Carry and dividends can cause deviations. Investigate mismatches before changing
thresholds. Missing pairs cannot certify adjustment. Signals and stops use
adjusted spot. Intrinsic settlement itself belongs to Phase 2.
