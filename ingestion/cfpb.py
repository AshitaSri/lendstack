"""CFPB consumer complaints: real, public complaints about lenders, with personal details removed.

The CFPB (Consumer Financial Protection Bureau) is the US agency that protects borrowers.
People file complaints about lenders; the CFPB publishes them for free through a search API:

    GET https://www.consumerfinance.gov/data-research/consumer-complaints/search/api/v1/
        ?product=Mortgage&date_received_min=2026-11-01&date_received_max=2026-11-07&size=10000
    -> {"hits": {"total": {"value": 865}, "hits": [{"_source": {"complaint_id": ..., ...}}]}}

We load complaints about the three kinds of loan our fake lender sells, a week at a time:
- Incremental: each run starts 30 days before the bookmark (the last week already saved),
  because complaints are published days or weeks after they are received.
- Nothing silently cut off: if an answer holds fewer complaints than its total, the week is
  split in half and each half asked again, down to a single day.
- Polite: retries come from ingestion/http.py, plus a short pause between requests.
- Every answer is kept in its own file in the landing zone (never overwritten).
"""

import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

import httpx

from ingestion.http import FetchError, get_json

BASE_URL = "https://www.consumerfinance.gov/data-research/consumer-complaints/search/api/v1/"

# Our names -> CFPB's product names (the three kinds of loan LendStack sells).
PRODUCTS = {
    "mortgage": "Mortgage",
    "vehicle_loan": "Vehicle loan or lease",
    "personal_loan": "Payday loan, title loan, personal loan, or advance loan",
}

FIRST_DATE = date(2026, 9, 1)  # the first load goes back about 3 months
LOOKBACK_DAYS = 30
WINDOW_DAYS = 7
PAGE_SIZE = 10_000
PAUSE_SECONDS = 0.3
STATE_KEY = "cfpb/_state.json"  # the bookmark: last week saved, per product


def weeks(start: date, end: date) -> list[tuple[date, date]]:
    """7-day windows from `start` to `end`, both ends included."""
    windows = []
    while start <= end:
        windows.append((start, min(start + timedelta(days=WINDOW_DAYS - 1), end)))
        start += timedelta(days=WINDOW_DAYS)
    return windows


def start_date(last_saved: str | None) -> date:
    if last_saved is None:
        return FIRST_DATE
    return max(FIRST_DATE, date.fromisoformat(last_saved) - timedelta(days=LOOKBACK_DAYS))


def fetch_window(
    client: httpx.Client,
    product: str,
    start: date,
    end: date,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict]:
    """All complaints about `product` received from `start` to `end` (both included)."""
    params = {
        "product": product,
        "date_received_min": start.isoformat(),
        "date_received_max": end.isoformat(),
        "size": PAGE_SIZE,
        "sort": "created_date_desc",
        "no_aggs": "true",
    }
    answer = get_json(client, BASE_URL, params, label=f"{product} {start}..{end}", sleep=sleep)
    sleep(PAUSE_SECONDS)
    hits = answer["hits"]["hits"]
    total = answer["hits"]["total"]
    total = total["value"] if isinstance(total, dict) else total
    if len(hits) >= total:
        return [hit["_source"] for hit in hits]
    if start == end:
        raise FetchError(f"{product} {start}: {total} complaints in one day, only got {len(hits)}")
    middle = start + (end - start) // 2  # too many: ask for each half separately
    return fetch_window(client, product, start, middle, sleep) + fetch_window(
        client, product, middle + timedelta(days=1), end, sleep
    )


def raw_key(product_slug: str, start: date, end: date, fetched_at: datetime) -> str:
    return (
        f"cfpb/{product_slug}/received={start.isoformat()}_{end.isoformat()}"
        f"/fetched={fetched_at:%Y-%m-%dT%H-%M-%SZ}.json"
    )


def load_complaints(
    http: httpx.Client,
    landing,
    today: date,
    fetched_at: datetime,
    products: dict[str, str] = PRODUCTS,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, int]:
    """For each product, save each week's complaints to the landing zone, then move the
    bookmark. Returns {product slug: complaints saved}."""
    state = landing.get_json(STATE_KEY) or {}
    saved = {}
    for slug, product in products.items():
        saved[slug] = 0
        for start, end in weeks(start_date(state.get(slug)), today):
            complaints = fetch_window(http, product, start, end, sleep)
            landing.put_json(
                raw_key(slug, start, end, fetched_at),
                {
                    "source": BASE_URL,
                    "product": product,
                    "date_received_min": start.isoformat(),
                    "date_received_max": end.isoformat(),
                    "fetched_at": fetched_at.isoformat(),
                    "complaints": complaints,
                },
            )
            saved[slug] += len(complaints)
            if end.isoformat() > state.get(slug, ""):
                state[slug] = end.isoformat()
                landing.put_json(STATE_KEY, state)  # only after the week is saved
    return saved


def main() -> int:
    from ingestion.landing import S3Landing

    with httpx.Client() as http:
        saved = load_complaints(http, S3Landing(), date.today(), datetime.now(UTC))
    for slug, count in saved.items():
        print(f"{slug:<14} {count:>6} complaints saved")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
