"""FRED client tests. They use a PRETEND FRED (httpx.MockTransport): no internet, no API key."""

from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest

from ingestion.fred import (
    FIRST_DATE,
    STATE_KEY,
    FredError,
    fetch_observations,
    load_series,
    parse_observations,
    raw_key,
    start_date,
)
from ingestion.http import MAX_ATTEMPTS
from ingestion.landing import MemoryLanding

FAKE_KEY = "fake-key-1234567890"
ANSWER = {
    "observations": [
        {"date": "2026-01-01", "value": "6.91"},
        {"date": "2026-01-08", "value": "."},  # FRED's way of saying "missing"
    ]
}


def pretend_fred(*responses):
    """A fake FRED that answers with `responses` in order. Records what it was asked."""
    requests, answers = [], list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return httpx.Client(transport=httpx.MockTransport(handler)), requests


def ok():
    return httpx.Response(200, json=ANSWER)


# ---------- incremental ----------


def test_first_load_starts_at_the_beginning_of_history():
    assert start_date(None) == FIRST_DATE


def test_later_loads_look_back_30_days_for_revisions():
    assert start_date(date(2026, 3, 1)) == date(2026, 1, 30)


def test_the_request_asks_only_for_dates_from_the_start():
    client, requests = pretend_fred(ok())
    fetch_observations(client, "MORTGAGE30US", date(2026, 1, 30), FAKE_KEY)
    params = requests[0].url.params
    assert params["series_id"] == "MORTGAGE30US"
    assert params["observation_start"] == "2026-01-30"
    assert params["file_type"] == "json"


# ---------- retries ----------


def test_brief_failures_are_retried_with_growing_waits():
    client, requests = pretend_fred(
        httpx.Response(503),
        httpx.ConnectTimeout("slow"),
        httpx.Response(429, json={"error_message": "Too many requests"}),
        ok(),
    )
    waits = []
    assert fetch_observations(client, "DGS10", FIRST_DATE, FAKE_KEY, sleep=waits.append) == ANSWER
    assert len(requests) == 4
    assert waits == [2, 4, 8]  # exponential backoff


def test_gives_up_after_max_attempts():
    client, requests = pretend_fred(*[httpx.Response(500)] * MAX_ATTEMPTS)
    waits = []
    with pytest.raises(FredError, match=f"gave up after {MAX_ATTEMPTS} attempts"):
        fetch_observations(client, "DGS10", FIRST_DATE, FAKE_KEY, sleep=waits.append)
    assert len(requests) == MAX_ATTEMPTS
    assert waits == [2, 4, 8, 16]


def test_permanent_errors_are_not_retried():
    bad_key = httpx.Response(
        400,
        json={"error_message": "Bad Request. The value for variable api_key is not registered."},
    )
    client, requests = pretend_fred(bad_key)
    with pytest.raises(FredError, match="HTTP 400.*not registered"):
        fetch_observations(client, "DGS10", FIRST_DATE, FAKE_KEY, sleep=lambda s: None)
    assert len(requests) == 1


# ---------- the key never leaks ----------


def test_api_key_never_appears_in_error_messages():
    # Worst case: FRED's error text repeats the key back to us.
    echo = httpx.Response(400, json={"error_message": f"api_key {FAKE_KEY} is not registered"})
    client, _ = pretend_fred(echo)
    with pytest.raises(FredError) as caught:
        fetch_observations(client, "DGS10", FIRST_DATE, FAKE_KEY, sleep=lambda s: None)
    assert FAKE_KEY not in str(caught.value)
    assert "***" in str(caught.value)


# ---------- parsing ----------


def test_missing_values_become_none():
    assert parse_observations(ANSWER) == [
        (date(2026, 1, 1), Decimal("6.91")),
        (date(2026, 1, 8), None),
    ]


# ---------- loading into the landing zone (pretend storage too) ----------


NOW = datetime(2026, 12, 2, 10, 15, 3, tzinfo=UTC)


def answer_with(*pairs):
    return httpx.Response(200, json={"observations": [{"date": d, "value": v} for d, v in pairs]})


def test_first_load_saves_the_raw_answer_and_sets_the_bookmark():
    client, requests = pretend_fred(answer_with(("2026-11-18", "7.30"), ("2026-11-25", "7.21")))
    landing = MemoryLanding()

    summary = load_series(client, landing, ["MORTGAGE30US"], FAKE_KEY, NOW)

    assert requests[0].url.params["observation_start"] == FIRST_DATE.isoformat()
    assert landing.get_json(raw_key("MORTGAGE30US", NOW))["observations"][1]["value"] == "7.21"
    assert landing.get_json(STATE_KEY) == {"MORTGAGE30US": "2026-11-25"}
    assert summary == {"MORTGAGE30US": (2, date(2026, 11, 25))}


def test_next_load_starts_from_the_bookmark_minus_30_days():
    landing = MemoryLanding()
    landing.put_json(STATE_KEY, {"MORTGAGE30US": "2026-11-25"})
    client, requests = pretend_fred(answer_with(("2026-12-02", "7.15")))

    load_series(client, landing, ["MORTGAGE30US"], FAKE_KEY, NOW)

    assert requests[0].url.params["observation_start"] == "2026-10-26"
    assert landing.get_json(STATE_KEY) == {"MORTGAGE30US": "2026-12-02"}


def test_bookmark_ignores_missing_values_and_never_moves_backwards():
    landing = MemoryLanding()
    landing.put_json(STATE_KEY, {"DGS10": "2026-11-27"})
    client, _ = pretend_fred(answer_with(("2026-11-26", "4.10"), ("2026-12-01", ".")))

    load_series(client, landing, ["DGS10"], FAKE_KEY, NOW)

    assert landing.get_json(STATE_KEY) == {"DGS10": "2026-11-27"}


def test_a_failed_series_does_not_move_its_bookmark():
    landing = MemoryLanding()
    landing.put_json(STATE_KEY, {"MORTGAGE30US": "2026-11-25"})
    client, _ = pretend_fred(httpx.Response(400, json={"error_message": "Bad Request"}))

    with pytest.raises(FredError):
        load_series(client, landing, ["MORTGAGE30US"], FAKE_KEY, NOW)

    assert landing.get_json(STATE_KEY) == {"MORTGAGE30US": "2026-11-25"}
    assert landing.list_keys("fred/MORTGAGE30US/") == []


def test_the_api_key_is_never_saved_in_the_landing_zone():
    client, _ = pretend_fred(answer_with(("2026-11-25", "7.21")))
    landing = MemoryLanding()
    load_series(client, landing, ["MORTGAGE30US"], FAKE_KEY, NOW)
    assert all(FAKE_KEY not in str(data) for data in landing.files.values())


def test_every_download_is_kept_in_its_own_file():
    landing = MemoryLanding()
    first, _ = pretend_fred(answer_with(("2026-11-18", "7.30"), ("2026-11-25", "7.21")))
    second, _ = pretend_fred(answer_with(("2026-11-25", "7.21")))
    later = datetime(2026, 12, 2, 11, 0, 0, tzinfo=UTC)  # same day, an hour later

    load_series(first, landing, ["MORTGAGE30US"], FAKE_KEY, NOW)
    load_series(second, landing, ["MORTGAGE30US"], FAKE_KEY, later)

    assert landing.list_keys("fred/MORTGAGE30US/") == [
        "fred/MORTGAGE30US/fetched=2026-12-02T10-15-03Z.json",
        "fred/MORTGAGE30US/fetched=2026-12-02T11-00-00Z.json",
    ]
    assert len(landing.get_json(raw_key("MORTGAGE30US", NOW))["observations"]) == 2  # kept
