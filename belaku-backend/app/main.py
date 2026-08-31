import asyncio
import base64
import logging
import os
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from agent import graph as agent
from agent import prompts
from app import followup, stt
from app.db import get_session
from app.models import Conversation, Lead, LeadSource, MessageDirection, MessageType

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


class Voice(BaseModel):
    seconds: float = 0
    mimetype: str = ""
    ptt: bool = False


class InboundMessage(BaseModel):
    phone_number: str
    message_text: str
    jid: str | None = None  # full sender JID; optional so older gateway builds still work
    # a voice note: message_text is empty and the audio arrives base64-encoded.
    # null audio means the gateway refused or failed to download it.
    voice: Voice | None = None
    audio_base64: str | None = None


class SendRequest(BaseModel):
    to: str
    text: str


@app.get("/health")
def health():
    return {"ok": True, "service": "backend"}


def _to_text(msg: InboundMessage) -> tuple[str, MessageType, str | None]:
    """Whatever arrived -> (text for the agent, how to log it, refusal reply or None).

    A refusal short-circuits the agent but is still logged and still answered, so a
    voice note we cannot use never looks to the patient like it was ignored.
    """
    if msg.voice is None:
        return msg.message_text, MessageType.text, None

    audio = base64.b64decode(msg.audio_base64) if msg.audio_base64 else None

    if stt.too_big(audio, msg.voice.seconds):
        log.warning("voice note refused: %ss, %s bytes", msg.voice.seconds, len(audio or b""))
        return (
            f"[voice note, {msg.voice.seconds:.0f}s — too long to transcribe]",
            MessageType.voice_transcript,
            prompts.VOICE_TOO_LONG.format(seconds=stt.MAX_SECONDS),
        )

    if audio is None:  # gateway could not fetch the media
        log.warning("voice note arrived with no audio")
        return "[voice note, download failed]", MessageType.voice_transcript, prompts.VOICE_UNCLEAR

    transcript = stt.transcribe(audio, msg.voice.mimetype)
    if not transcript:  # stt already logged why
        return "[voice note, not transcribable]", MessageType.voice_transcript, prompts.VOICE_UNCLEAR

    return transcript, MessageType.voice_transcript, None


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

    text, kind, refusal = _to_text(msg)
    session.add(
        Conversation(
            lead_id=lead.id,
            direction=MessageDirection.inbound,
            message_text=text,
            message_type=kind,
        )
    )
    # A transcript is just text from here on: same graph, same nodes, no voice branch.
    reply = refusal or agent.run(session, lead, text)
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
