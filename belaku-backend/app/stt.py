"""Kannada speech-to-text via Sarvam AI. Voice in, text out — no TTS here.

Everything downstream of transcribe() treats the result as if the patient had typed it,
so the agent graph needs no knowledge that voice exists.
"""

import logging
import os
import time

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
# set to a path to keep audio Sarvam rejected, for replay. Patient audio: off by default.
DUMP_DIR = os.environ.get("VOICE_DUMP_DIR", "")
# -------------------------------------------------------------------------


def too_big(audio: bytes | None, seconds: float) -> bool:
    """Checked again here, not only in the gateway: an older gateway build, or anything
    else posting to the webhook, must not be able to run up the bill."""
    return seconds > MAX_SECONDS or (audio is not None and len(audio) > MAX_BYTES)


def _dump(audio: bytes) -> None:
    """Keep the audio that Sarvam rejected, so probe_sarvam.py can replay the exact
    bytes instead of a synthetic file. Off unless VOICE_DUMP_DIR is set — this is
    patient audio, so it is not written by default."""
    if not DUMP_DIR:
        return
    try:
        os.makedirs(DUMP_DIR, exist_ok=True)
        path = os.path.join(DUMP_DIR, f"rejected-{int(time.time())}-{len(audio)}b.ogg")
        with open(path, "wb") as fh:
            fh.write(audio)
        log.error("wrote the rejected audio to %s — replay it with probe_sarvam.py", path)
    except Exception:
        log.exception("could not write the rejected audio")


def transcribe(audio: bytes, mimetype: str = "audio/ogg") -> str | None:
    """Kannada audio -> text. None on any failure; the caller sends the fallback reply.

    Never raises: a transcription problem must degrade to "please type it" rather than
    500 the webhook, which would make the gateway look like it dropped the message.
    """
    # Sarvam matches the part's Content-Type against an allowlist exactly: "audio/ogg"
    # is accepted, WhatsApp's "audio/ogg; codecs=opus" is not. The codec parameter is
    # legal in the header and useless to them, so drop it rather than the whole type.
    content_type = (mimetype or "").split(";")[0].strip() or "audio/ogg"

    try:
        r = httpx.post(
            SARVAM_URL,
            headers={"api-subscription-key": os.environ.get("SARVAM_API_KEY", "")},
            files={"file": ("voice.ogg", audio, content_type)},
            data={"model": SARVAM_MODEL, "language_code": LANGUAGE},
            timeout=TIMEOUT,
        )
    except Exception:
        log.exception(
            "sarvam request never completed (%s bytes, %s, model=%s, lang=%s)",
            len(audio), content_type, SARVAM_MODEL, LANGUAGE,
        )
        return None

    if r.is_error:
        # The body is the only thing that says *why* — a 400 is usually the audio
        # container, a field name, or the language code, and the status alone
        # cannot tell those apart. raise_for_status() would have thrown it away.
        log.error(
            "sarvam %s (%s bytes, sent as %s, model=%s, lang=%s): %s",
            r.status_code, len(audio), content_type, SARVAM_MODEL, LANGUAGE, r.text[:2000],
        )
        _dump(audio)
        return None

    try:
        transcript = (r.json().get("transcript") or "").strip()
    except Exception:
        log.exception("sarvam returned a %s that is not the expected JSON: %r",
                      r.headers.get("content-type"), r.text[:500])
        return None

    if not transcript:
        # silence, background noise, or a language the model could not place
        log.warning("sarvam returned an empty transcript for %s bytes", len(audio))
        return None

    log.info("transcribed %s bytes -> %r", len(audio), transcript[:80])
    return transcript
