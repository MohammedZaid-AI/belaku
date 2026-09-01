"""Print Sarvam's actual response body for a few request shapes.

    docker compose exec backend python probe_sarvam.py [audio-file]

With no argument it sends a generated 16kHz mono WAV, which isolates "is our request
shape right?" from "is WhatsApp's opus the problem?". Pass a real failing voice note
(see save_voice_note below) to reproduce the 400 exactly.

Not a test — a diagnostic. Each run spends real API calls.
"""

import io
import math
import struct
import sys
import wave

import httpx
from dotenv import load_dotenv

load_dotenv()

from app import stt  # noqa: E402  (after load_dotenv, so its env-driven config is real)


def tone_wav(seconds: float = 2.0, rate: int = 16000) -> bytes:
    """16kHz mono PCM — the format Sarvam documents as working best."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(
            b"".join(
                struct.pack("<h", int(8000 * math.sin(2 * math.pi * 220 * i / rate)))
                for i in range(int(rate * seconds))
            )
        )
    return buf.getvalue()


def call(label: str, filename: str, audio: bytes, content_type: str, **data) -> None:
    import os

    try:
        r = httpx.post(
            stt.SARVAM_URL,
            headers={"api-subscription-key": os.environ.get("SARVAM_API_KEY", "")},
            files={"file": (filename, audio, content_type)},
            data=data,
            timeout=stt.TIMEOUT,
        )
        print(f"[{r.status_code}] {label}")
        print(f"        file=({filename!r}, {len(audio)} bytes, {content_type!r}) data={data}")
        print(f"        body={r.text[:600]}\n")
    except Exception as e:  # network/TLS, not an API answer
        print(f"[ERR] {label}: {type(e).__name__}: {e}\n")


def main() -> None:
    if len(sys.argv) > 1:
        audio, name, ctype = open(sys.argv[1], "rb").read(), sys.argv[1], "audio/ogg; codecs=opus"
        print(f"using {name} ({len(audio)} bytes)\n")
    else:
        audio, name, ctype = tone_wav(), "voice.wav", "audio/wav"
        print(f"using a generated 16kHz WAV ({len(audio)} bytes)\n")

    base = dict(model=stt.SARVAM_MODEL, language_code=stt.LANGUAGE)

    # exactly what app/stt.py sends today
    call("as the backend sends it", "voice.ogg", audio, ctype, **base)
    # hypothesis: the ";codecs=opus" parameter on the part's Content-Type
    call("content-type without parameters", "voice.ogg", audio, ctype.split(";")[0], **base)
    # hypothesis: filename extension is used for format sniffing
    call("filename matching the real format", name, audio, ctype.split(";")[0], **base)
    # hypothesis: the language code
    call("no language_code", name, audio, ctype.split(";")[0], model=stt.SARVAM_MODEL)
    # hypothesis: the model name
    call("no model", name, audio, ctype.split(";")[0], language_code=stt.LANGUAGE)


if __name__ == "__main__":
    main()
