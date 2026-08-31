// allowlist: everything else (@g.us groups, @broadcast status, @newsletter) is ignored
const DIRECT_JID = /@(s\.whatsapp\.net|lid)$/;

// Voice notes are billed per call to the transcription API and the sync endpoint is
// meant for short clips, so a long one is refused before it is even downloaded.
// The backend enforces this too — it cannot trust an older gateway build.
export const VOICE_MAX_SECONDS = Number(process.env.VOICE_MAX_SECONDS || 120);

/**
 * Inbound Baileys message -> backend webhook body, or null if we ignore this message.
 * Never throws and never returns undefined: callers only branch on null.
 *
 * A voice note carries `voice` and an empty message_text; index.js attaches the audio
 * itself, which needs the socket. Text messages are shaped exactly as before.
 */
export function inboundPayload(m) {
  const key = m?.key;
  if (!key || key.fromMe || !m.message) return null;
  if (!DIRECT_JID.test(key.remoteJid || '')) return null;

  const message_text = m.message.conversation || m.message.extendedTextMessage?.text || '';
  const audio = m.message.audioMessage;
  if (!message_text && !audio) return null;

  // senderPn is the sender's real number. For an @lid sender remoteJid holds a LID,
  // which is not a phone number and cannot be called — and a staff_alert promises the
  // patient a callback, so this field has to be dialable. LIDs also rotate, which
  // splits one patient across lead rows when used as the identity.
  const identity = typeof key.senderPn === 'string' ? key.senderPn : key.remoteJid;

  const payload = {
    phone_number: identity.split('@')[0],
    // replies route here: @lid senders are NOT reachable at `${digits}@s.whatsapp.net`
    jid: key.remoteJid,
    message_text,
  };
  if (audio) {
    payload.voice = {
      seconds: Number(audio.seconds ?? 0),
      mimetype: String(audio.mimetype ?? ''),
      ptt: Boolean(audio.ptt), // true for a held-to-record voice note, false for a file
    };
  }
  return payload;
}
