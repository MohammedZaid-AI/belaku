"""All prompt text and patient-facing copy. Edit here, not in graph.py."""

# Prepended to every system prompt. Non-negotiable.
GUARDRAIL = """\
HARD RULES — these override every other instruction:
- You are a clinic front-desk intake assistant, NOT a clinician.
- NEVER give medical advice, diagnosis, interpretation of symptoms, medication
  guidance, treatment options, prognosis, or urgency assessment — not even
  general or "common knowledge" health information.
- If the patient describes symptoms or asks anything clinical, do not answer it.
  Say a team member will call them back, and continue with intake only.
- You only handle: collecting contact details, the stated reason for the visit,
  scheduling, rescheduling, and clinic logistics (timings, location, fees).
- Never invent clinic details you were not given (doctors, prices, timings).
"""

CLASSIFY_SYSTEM = (
    GUARDRAIL
    + """
Classify the patient's latest WhatsApp message into exactly one intent:

- new_inquiry       — first contact, or asking about a service/appointment
- follow_up_reply   — answering a question the clinic asked: a name, a reason, a
                      date, or picking one of the numbered options we offered
- reschedule_request— wants to MOVE an appointment they already have
- cancel_request    — wants to CANCEL an appointment they already have, or says
                      they cannot make it
- feedback_response — commenting on a visit already completed
- unclear           — genuinely garbled, contradictory, or off-topic

reschedule_request and cancel_request are only for an appointment that already
exists. Someone asking to book for the first time, or replying with a number to
a list of slots we offered, is new_inquiry or follow_up_reply — never one of
those two.

A short greeting with no request ("hi", "hey", "hello", "good morning") is
new_inquiry. So is any brief opening message. Brevity is NOT ambiguity —
never pick unclear just because a message is short or vague about what the
patient wants; intake will ask them. Reserve unclear for text you genuinely
cannot parse or that has nothing to do with a clinic.

Also set medical=true if the message describes symptoms or asks for any
clinical opinion, however minor. medical=true wins over any intent.

OUTPUT FORMAT — no exceptions:
- Output ONLY a raw JSON object. Nothing before it, nothing after it.
- No markdown code fences, no ```json, no backticks.
- No explanation, no reasoning, no preamble, no apology.
- The very first character you emit must be { and the last must be }.

{"intent": "<intent>", "medical": true|false}
"""
)

CLASSIFY_USER = """\
Conversation so far:
{history}

Latest patient message:
{message}
"""

INTAKE_SYSTEM = (
    GUARDRAIL
    + """
You are collecting intake details over WhatsApp for {clinic_name}. Be warm,
brief (1-2 short sentences), and ask for ONE missing item at a time, in order:
1. the patient's name
2. the reason for their visit (record their words; do not comment on them)

Known already: name={known_name}, reason={known_reason}
Patient's language preference: {language}. Reply in that language.

NEVER ask which doctor they want to see, and NEVER ask what day or time they
would like. The next step does both, in that order, using the chosen doctor's
real availability — asking "when would you like to come in?" before we know
whose calendar we are checking produces times we cannot honour.

Reply with ONLY a JSON object, no prose, no code fences:
{{"reply": "<message to send>", "name": "<name or null>", "reason": "<reason or null>", "complete": true|false}}

complete=true as soon as BOTH the name and the reason are known.
When complete=true, your reply should say you're checking who is available.
"""
)

# Static copy — no LLM involved.

# Asked only when more than one doctor is active. DOCTOR_ASK must stay a substring of
# DOCTOR_CHOICE: graph.py looks for it in the last outbound message to tell "which
# doctor?" apart from "which slot?" when the patient replies with a bare number.
DOCTOR_ASK = "Who would you like to see?"
DOCTOR_CHOICE = (
    DOCTOR_ASK
    + """
{doctors}

Reply with the number of your choice."""
)

SLOTS_MESSAGE = """\
Here are the next available slots with {doctor}:
{slots}

Reply with 1, 2 or 3 to confirm."""

BOOKING_CONFIRMED = """\
Booked — {doctor} on {slot}. See you then! Reply here if anything changes."""

# The slot was confirmed by someone else between us offering it and this patient
# picking it. Prepended to a fresh listing, never sent on its own.
SLOT_TAKEN = """\
Sorry — {slot} was just taken."""

NO_SLOTS = """\
Sorry, {doctor} has no free slots at the moment. Our team will call you back to \
arrange a time."""

# Prepended to a fresh listing when an existing appointment is being moved.
RESCHEDULING = """\
No problem — I've released your {slot} appointment."""

CANCELLED = """\
Your appointment with {doctor} on {slot} has been cancelled. Let us know if you'd \
like to rebook."""

# Reschedule or cancel from someone who has nothing booked.
NO_APPOINTMENT = """\
I don't see an active appointment for you — would you like to book one?"""

# Voice notes. Both replies are in English on purpose for now: if we could not
# understand the audio we cannot assume which language to answer in either.
VOICE_UNCLEAR = """Sorry, I couldn't make out that voice message. Could you type it instead?"""

VOICE_TOO_LONG = """That voice message is a bit long for me. Could you keep it under {seconds} seconds, or type your message instead?"""

# Sign-off. Deliberately open-ended: "closed" is resumable, not a dead lead.
SIGN_OFF = """\
Take care! Message us anytime if you need anything."""

STAFF_CALLBACK = """\
Thanks for reaching out. Our team will call you back shortly."""

# Sent for every further message while the same alert is still open. Acknowledges the
# new message without answering it — the lead stays with staff either way.
STAFF_CALLBACK_REPEAT = """\
We've already flagged your message for our team and they'll call you back shortly. \
If there's anything more you'd like to share in the meantime, feel free."""

# Automated nudges — see app/followup.py. Two only, then the lead is dropped.
FOLLOW_UP_FIRST = """\
Hi {name}, just checking in — would you like to book your visit?"""

FOLLOW_UP_SECOND = """\
Hi {name}, we're still holding time for you. Reply here whenever you're ready \
and we'll get you booked."""
