"""Connect to LendStack's MongoDB using settings from the environment (.env locally)."""

import os

from pymongo import MongoClient

DB_NAME = "lendstack"
EVENTS = "borrower_events"


def connect_mongo(**kwargs) -> MongoClient:
    """Open a client. Extra keyword arguments go straight to MongoClient()."""
    password = os.environ.get("MONGO_ROOT_PASSWORD")
    if not password:
        raise RuntimeError("MONGO_ROOT_PASSWORD is not set. Run `make env`, then use make targets.")
    return MongoClient(
        host=os.environ.get("MONGO_HOST", "localhost"),
        port=int(os.environ.get("MONGO_PORT", "27018")),
        username=os.environ.get("MONGO_ROOT_USER", "lendstack"),
        password=password,
        tz_aware=True,
        **kwargs,
    )
