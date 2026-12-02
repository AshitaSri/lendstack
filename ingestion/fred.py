"""FRED API client: download US interest-rate series from the Federal Reserve (public data).

FRED = Federal Reserve Economic Data. One request returns a series' observations:

    GET https://api.stlouisfed.org/fred/series/observations
        ?series_id=MORTGAGE30US&observation_start=2026-01-01&file_type=json&api_key=...
    -> {"observations": [{"date": "2026-01-01", "value": "6.91"}, ...]}

Three habits of a good API loader:
1. Incremental: ask only for recent data, not all history every time. We start 30 days before
   the last date we already have, because FRED sometimes revises recent values.
2. Retries: if the network or FRED fails for a moment (timeouts, HTTP 429 "too many requests",
   HTTP 5xx), wait and try again: 2 s, 4 s, 8 s, 16 s (exponential backoff), then give up.
   A permanent error (e.g. HTTP 400 "bad API key") is NOT retried: it won't fix itself.
3. Secrets stay secret: the API key is never printed, even inside error messages.
"""

import time
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal

import httpx

BASE_URL = "https://api.stlouisfed.org/fred/series/observations"

SERIES = {
    "MORTGAGE30US": "30-year fixed mortgage rate, weekly, %",
    "MORTGAGE15US": "15-year fixed mortgage rate, weekly, %",
    "DGS10": "10-year Treasury yield, daily, %",
    "FEDFUNDS": "Federal funds effective rate, monthly, %",
}

FIRST_DATE = date(2020, 1, 1)  # how far back the first load goes
REVISION_LOOKBACK_DAYS = 30
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 5
TIMEOUT_SECONDS = 10


class FredError(Exception):
    """FRED could not give us the data (after retries, or a permanent error)."""


def redact(text: str, api_key: str) -> str:
    return text.replace(api_key, "***") if api_key else text


def start_date(last_loaded: date | None) -> date:
    """Where the next request should start (incremental load with a look-back window)."""
    if last_loaded is None:
        return FIRST_DATE
    return last_loaded - timedelta(days=REVISION_LOOKBACK_DAYS)


def fetch_observations(
    client: httpx.Client,
    series_id: str,
    start: date,
    api_key: str,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """Return FRED's raw JSON answer for `series_id` from `start` on, retrying brief failures."""
    params = {
        "series_id": series_id,
        "observation_start": start.isoformat(),
        "file_type": "json",
        "api_key": api_key,
    }
    problem = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = client.get(BASE_URL, params=params, timeout=TIMEOUT_SECONDS)
        except httpx.TransportError as exc:  # timeout, connection refused, DNS failure...
            problem = f"network error: {exc.__class__.__name__}"
        else:
            if response.status_code == 200:
                return response.json()
            message = _error_message(response)
            if response.status_code not in RETRYABLE_STATUS:
                raise FredError(
                    redact(f"{series_id}: HTTP {response.status_code}: {message}", api_key)
                )
            problem = f"HTTP {response.status_code}"
        if attempt < MAX_ATTEMPTS:
            sleep(2**attempt)  # 2, 4, 8, 16 seconds
    raise FredError(
        redact(f"{series_id}: gave up after {MAX_ATTEMPTS} attempts ({problem})", api_key)
    )


def _error_message(response: httpx.Response) -> str:
    try:
        return response.json().get("error_message", "")
    except ValueError:
        return response.text[:200]


def parse_observations(raw: dict) -> list[tuple[date, Decimal | None]]:
    """(date, value) pairs. FRED writes a missing value as "." -> None."""
    return [
        (date.fromisoformat(obs["date"]), None if obs["value"] == "." else Decimal(obs["value"]))
        for obs in raw["observations"]
    ]
