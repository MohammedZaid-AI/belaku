import asyncio
import logging
import os
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from agent import graph as agent
from app import followup
from app.db import get_session
from app.models import Conversation, Lead, LeadSource, MessageDirection

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("belaku")

GATEWAY_SEND_URL = os.environ.get("GATEWAY_SEND_URL", "http://gateway:3000/send")
GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://gateway:3000")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(followup.loop())
    yield
    task.cancel()


app = FastAPI(title="Belaku Backend", lifespan=lifespan)


class InboundMessage(BaseModel):
    phone_number: str
    message_text: str
    jid: str | None = None  # full sender JID; optional so older gateway builds still work


class SendRequest(BaseModel):
    to: str
    text: str


@app.get("/health")
def health():
    return {"ok": True, "service": "backend"}


@app.post("/webhook/inbound")
def inbound(msg: InboundMessage, session: Session = Depends(get_session)):
    """Baileys gateway -> agent -> gateway. Sync on purpose: FastAPI runs it in a threadpool."""
    lead = session.scalar(select(Lead).where(Lead.phone_number == msg.phone_number))
    if lead is None:
        lead = Lead(
            phone_number=msg.phone_number,
            sender_jid=msg.jid,
            source=LeadSource.whatsapp_inbound,
        )
        session.add(lead)
        session.flush()
    elif msg.jid and lead.sender_jid != msg.jid:
        lead.sender_jid = msg.jid  # latest JID wins: a lead can move between namespaces

    session.add(
        Conversation(lead_id=lead.id, direction=MessageDirection.inbound, message_text=msg.message_text)
    )
    reply = agent.run(session, lead, msg.message_text)
    session.add(Conversation(lead_id=lead.id, direction=MessageDirection.outbound, message_text=reply))
    session.commit()

    # route by JID; digits are only a fallback for leads that never messaged in
    send(SendRequest(to=lead.sender_jid or msg.phone_number, text=reply))
    return {"ok": True, "lead_id": lead.id, "stage": lead.stage.value}


@app.post("/send")
def send(req: SendRequest):
    r = httpx.post(GATEWAY_SEND_URL, json=req.model_dump(), timeout=15)
    return {"status": r.status_code, "body": r.json()}


@app.get("/ping-gateway")
def ping_gateway():
    r = httpx.get(f"{GATEWAY_URL}/health", timeout=10)
    return {"ok": r.is_success, "gateway": r.json()}
