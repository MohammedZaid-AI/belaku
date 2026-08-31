"""Kannada speech-to-text via Sarvam AI. Voice in, text out — no TTS here.

Everything downstream of transcribe() treats the result as if the patient had typed it,
so the agent graph needs no knowledge that voice exists.
"""

import logging
import os

import httpx

log = logging.getLogger("belaku.stt")

SARVAM_URL = os.environ.get("SARVAM_STT_URL", "https://api.sarvam.ai/speech-to-text")
SARVAM_MODEL = os.environ.get("SARVAM_STT_MODEL", "saaras:v3")
LANGUAGE = os.environ.get("SARVAM_LANGUAGE", "kn-IN")  # Kannada

# --- cost / timeout guardrails -------------------------------------------
# A voice note is one paid API call, and a long one is both expensive and slow.
# ponytail: Sarvam documents this sync endpoint for quick clips (~30s) with a separate
# batch API for longer audio, so 120s may time out before it costs much. Drop
# VOICE_MAX_SECONDS to 30 if that starts happening, or move long notes to the batch API.
MAX_SECONDS = int(os.environ.get("VOICE_MAX_SECONDS", "120"))
MAX_BYTES = int(os.environ.get("VOICE_MAX_BYTES", str(6 * 1024 * 1024)))
TIMEOUT = float(os.environ.get("SARVAM_TIMEOUT", "60"))
# -------------------------------------------------------------------------


def too_big(audio: bytes | None, seconds: float) -> bool:
    """Checked again here, not only in the gateway: an older gateway build, or anything
    else posting to the webhook, must not be able to run up the bill."""
    return seconds > MAX_SECONDS or (audio is not None and len(audio) > MAX_BYTES)


def transcribe(audio: bytes, mimetype: str = "audio/ogg") -> str | None:
    """Kannada audio -> text. None on any failure; the caller sends the fallback reply.

    Never raises: a transcription problem must degrade to "please type it" rather than
    500 the webhook, which would make the gateway look like it dropped the message.
    """
    try:
        r = httpx.post(
            SARVAM_URL,
            headers={"api-subscription-key": os.environ.get("SARVAM_API_KEY", "")},
            files={"file": ("voice.ogg", audio, mimetype or "audio/ogg")},
            data={"model": SARVAM_MODEL, "language_code": LANGUAGE},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        transcript = (r.json().get("transcript") or "").strip()
    except Exception:
        log.exception("sarvam transcription failed (%s bytes)", len(audio))
        return None

    if not transcript:
        # silence, background noise, or a language the model could not place
        log.warning("sarvam returned an empty transcript for %s bytes", len(audio))
        return None

    log.info("transcribed %s bytes -> %r", len(audio), transcript[:80])
    return transcript
