"""Replies must be addressed to the stored JID, not rebuilt digits. `python test_inbound.py`"""

import os

os.environ.setdefault("GROQ_API_KEY", "test-key")
os.environ.setdefault("DATABASE_URL", "sqlite://")

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import main
from app.db import get_session
from app.models import Base, Lead

# `sqlite://` is in-memory *per connection*, and FastAPI runs sync endpoints in a
# threadpool worker. Without StaticPool the handler's thread gets its own empty
# database and every query fails with "no such table".
engine = create_engine(
    "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
)
Base.metadata.create_all(engine)
session = Session(engine)

sent = []


class _Resp:
    status_code = 200

    def json(self):
        return {"ok": True}


def _fake_post(url, json, timeout):
    sent.append(json)
    return _Resp()


main.app.dependency_overrides[get_session] = lambda: session
main.agent.run = lambda *a, **k: "ok"
main.httpx.post = _fake_post

client = TestClient(main.app)


def _post(payload):
    r = client.post("/webhook/inbound", json=payload)
    assert r.status_code == 200, r.text
    return sent[-1]


def test_lid_sender_is_replied_to_at_its_lid_jid():
    """The bug: 12345@lid is not reachable at 12345@s.whatsapp.net."""
    body = _post({"phone_number": "12345", "message_text": "hi", "jid": "12345@lid"})
    assert body["to"] == "12345@lid", body
    lead = session.scalar(select(Lead).where(Lead.phone_number == "12345"))
    assert lead.sender_jid == "12345@lid"


def test_jid_is_updated_when_the_sender_switches_namespace():
    body = _post({"phone_number": "12345", "message_text": "hi again", "jid": "12345@s.whatsapp.net"})
    assert body["to"] == "12345@s.whatsapp.net", body


def test_payload_without_jid_falls_back_to_digits():
    """Older gateway build / manual replay: gateway still reconstructs the JID."""
    body = _post({"phone_number": "919812345678", "message_text": "hi"})
    assert body["to"] == "919812345678", body


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"ok {name}")
