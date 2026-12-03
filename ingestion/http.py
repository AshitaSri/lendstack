"""Shared HTTP helper for API loaders: GET a JSON answer, retrying brief failures politely.

- Retried: timeouts and connection errors, HTTP 429 ("too many requests"), HTTP 5xx.
  Waits 2 s, 4 s, 8 s, 16 s between attempts (exponential backoff), then gives up.
- Not retried: other errors (e.g. HTTP 400 "bad request"): trying again won't fix them.
- A secret (e.g. an API key) is replaced with *** in every error message.
"""

import time
from collections.abc import Callable

import httpx

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 5
TIMEOUT_SECONDS = 30


class FetchError(Exception):
    """The source could not give us the data (after retries, or a permanent error)."""


def redact(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text


def get_json(
    client: httpx.Client,
    url: str,
    params: dict,
    label: str,
    secret: str = "",
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """GET `url` and return its JSON body. `label` names the request in error messages."""
    problem = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = client.get(url, params=params, timeout=TIMEOUT_SECONDS)
        except httpx.TransportError as exc:  # timeout, connection refused, DNS failure...
            problem = f"network error: {exc.__class__.__name__}"
        else:
            if response.status_code == 200:
                return response.json()
            if response.status_code not in RETRYABLE_STATUS:
                message = f"{label}: HTTP {response.status_code}: {_error_message(response)}"
                raise FetchError(redact(message, secret))
            problem = f"HTTP {response.status_code}"
        if attempt < MAX_ATTEMPTS:
            sleep(2**attempt)  # 2, 4, 8, 16 seconds
    raise FetchError(redact(f"{label}: gave up after {MAX_ATTEMPTS} attempts ({problem})", secret))


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:200]
    return str(body.get("error_message") or body.get("detail") or body)[:200]
