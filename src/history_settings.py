"""Calendar settings shared with offline tools that never load credentials."""

MIN_HISTORY_DATE = '2022-01-01'


def expected_sessions(start, expiry, holidays):
    import pandas as pd

    dates = pd.bdate_range(max(start, MIN_HISTORY_DATE), expiry)
    return set(dates.strftime('%Y-%m-%d')) - set(holidays)
