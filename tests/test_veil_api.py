"""veil HTTP API. Needs the `privacy` group (FastAPI); CI skips this file."""

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from privacy.veil.api import create_app  # noqa: E402
from privacy.veil.detect import detect  # noqa: E402
from privacy.veil.gateway import Gateway, LocalLLM  # noqa: E402


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(Gateway(LocalLLM(), detect, tmp_path / "audit.jsonl")))


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_chat_masks_and_restores_only_when_allowed(client):
    body = {"conversation_id": "c1", "message": "SSN 123-45-6789 please check"}
    masked = client.post("/v1/veil/chat", json=body).json()
    assert masked["decision"] == "sent"
    assert masked["masked_prompt"] == "SSN [SSN_1] please check"
    assert "123-45-6789" not in masked["answer"]

    restored = client.post("/v1/veil/chat", json=body | {"may_see_real_values": True}).json()
    assert "123-45-6789" in restored["answer"]


def test_empty_message_is_rejected(client):
    response = client.post("/v1/veil/chat", json={"conversation_id": "c1", "message": ""})
    assert response.status_code == 422
