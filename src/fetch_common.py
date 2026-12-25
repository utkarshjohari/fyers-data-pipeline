import logging
import time


def paced_call(fn, payload: dict, min_interval: float) -> dict:
    start = time.monotonic()
    resp = fn(payload)
    remaining = min_interval - (time.monotonic() - start)
    if remaining > 0:
        time.sleep(remaining)
    if not isinstance(resp, dict):
        raise RuntimeError(f"Unexpected FYERS response type: {type(resp).__name__}")
    if resp.get("code") == -429 or "429" in str(resp.get("message", "")):
        raise RuntimeError("Rate limit hit. Stopping immediately to avoid daily lockout.")
    return resp


def deduplicate(frame, keys, path):
    repeated = frame.loc[frame.duplicated(keys, keep=False)]
    if not repeated.empty and repeated.drop_duplicates().duplicated(keys).any():
        logging.warning("Conflicting duplicate bars in %s, keeping latest observations", path)
    return frame.drop_duplicates(keys, keep="last")
