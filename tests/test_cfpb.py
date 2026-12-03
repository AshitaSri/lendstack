"""CFPB loader tests, against a PRETEND CFPB API and pretend storage (no internet).

The pretend API holds a list of fake complaints, answers date-range searches like the real one,
and can be told to return at most `cap` complaints per answer, to force the week-splitting.
"""

from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from ingestion.cfpb import (
    FIRST_DATE,
    STATE_KEY,
    fetch_window,
    load_complaints,
    raw_key,
    start_date,
    weeks,
)
from ingestion.http import FetchError
from ingestion.landing import MemoryLanding

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
TODAY = NOW.date()
NO_WAIT = lambda seconds: None  # noqa: E731


def fake_complaints(per_day: int, start=FIRST_DATE, end=TODAY) -> list[dict]:
    complaints, day, n = [], start, 0
    while day <= end:
        for _ in range(per_day):
            n += 1
            complaints.append({"complaint_id": str(n), "date_received": f"{day}T12:00:00.000Z"})
        day += timedelta(days=1)
    return complaints


def pretend_cfpb(complaints: list[dict], cap: int = 10_000):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        low = request.url.params["date_received_min"]
        high = request.url.params["date_received_max"]
        found = [c for c in complaints if low <= c["date_received"][:10] <= high]
        hits = [{"_source": c} for c in found[:cap]]
        return httpx.Response(200, json={"hits": {"total": {"value": len(found)}, "hits": hits}})

    return httpx.Client(transport=httpx.MockTransport(handler)), requests


ONE_PRODUCT = {"mortgage": "Mortgage"}


# ---------- windows and bookmark ----------


def test_weeks_cover_every_day_once():
    windows = weeks(date(2026, 11, 1), date(2026, 11, 16))
    assert windows == [
        (date(2026, 11, 1), date(2026, 11, 7)),
        (date(2026, 11, 8), date(2026, 11, 14)),
        (date(2026, 11, 15), date(2026, 11, 16)),
    ]


def test_next_run_starts_30_days_back_but_never_before_the_first_date():
    assert start_date(None) == FIRST_DATE
    assert start_date("2026-11-30") == date(2026, 10, 31)
    assert start_date("2026-09-10") == FIRST_DATE


# ---------- nothing silently cut off ----------


def test_a_week_with_too_many_complaints_is_split_and_nothing_is_lost():
    data = fake_complaints(per_day=3, start=date(2026, 11, 1), end=date(2026, 11, 7))  # 21
    client, requests = pretend_cfpb(data, cap=5)  # the API returns at most 5 per answer
    got = fetch_window(client, "Mortgage", date(2026, 11, 1), date(2026, 11, 7), NO_WAIT)
    assert sorted(c["complaint_id"] for c in got) == sorted(c["complaint_id"] for c in data)
    assert len(requests) > 1


def test_one_day_with_too_many_complaints_is_an_error_not_a_silent_gap():
    data = fake_complaints(per_day=8, start=date(2026, 11, 1), end=date(2026, 11, 1))
    client, _ = pretend_cfpb(data, cap=5)
    with pytest.raises(FetchError, match="8 complaints in one day, only got 5"):
        fetch_window(client, "Mortgage", date(2026, 11, 1), date(2026, 11, 1), NO_WAIT)


# ---------- loading into the landing zone ----------


def test_first_load_saves_every_week_since_the_first_date():
    data = fake_complaints(per_day=2)
    client, _ = pretend_cfpb(data)
    landing = MemoryLanding()

    saved = load_complaints(client, landing, TODAY, NOW, ONE_PRODUCT, NO_WAIT)

    assert saved == {"mortgage": len(data)}
    files = landing.list_keys("cfpb/mortgage/")
    assert len(files) == len(weeks(FIRST_DATE, TODAY))
    first = landing.get_json(raw_key("mortgage", FIRST_DATE, FIRST_DATE + timedelta(6), NOW))
    assert first["product"] == "Mortgage" and len(first["complaints"]) == 14
    assert landing.get_json(STATE_KEY) == {"mortgage": TODAY.isoformat()}


def test_next_load_asks_only_for_the_last_30_days_and_keeps_old_files():
    data = fake_complaints(per_day=1)
    landing = MemoryLanding()
    client, _ = pretend_cfpb(data)
    load_complaints(client, landing, TODAY, NOW, ONE_PRODUCT, NO_WAIT)
    files_after_first = landing.list_keys("cfpb/")

    later = NOW + timedelta(hours=1)
    client, requests = pretend_cfpb(data)
    load_complaints(client, landing, TODAY, later, ONE_PRODUCT, NO_WAIT)

    first_asked = min(r.url.params["date_received_min"] for r in requests)
    assert first_asked == (TODAY - timedelta(days=30)).isoformat()
    assert set(files_after_first) <= set(landing.list_keys("cfpb/"))  # nothing overwritten


def test_a_failure_keeps_the_bookmark_at_the_last_saved_week():
    data = fake_complaints(per_day=1)
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 3:  # the third week fails permanently
            return httpx.Response(400, json={"detail": "bad request"})
        low, high = request.url.params["date_received_min"], request.url.params["date_received_max"]
        found = [c for c in data if low <= c["date_received"][:10] <= high]
        return httpx.Response(
            200,
            json={
                "hits": {"total": {"value": len(found)}, "hits": [{"_source": c} for c in found]}
            },
        )

    landing = MemoryLanding()
    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(FetchError):
        load_complaints(client, landing, TODAY, NOW, ONE_PRODUCT, NO_WAIT)

    second_week_end = weeks(FIRST_DATE, TODAY)[1][1]
    assert landing.get_json(STATE_KEY) == {"mortgage": second_week_end.isoformat()}
