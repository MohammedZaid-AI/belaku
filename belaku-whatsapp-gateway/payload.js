// allowlist: everything else (@g.us groups, @broadcast status, @newsletter) is ignored
const DIRECT_JID = /@(s\.whatsapp\.net|lid)$/;

/**
 * Inbound Baileys message -> backend webhook body, or null if we ignore this message.
 * Never throws and never returns undefined: callers only branch on null.
 */
export function inboundPayload(m) {
  const key = m?.key;
  if (!key || key.fromMe || !m.message) return null;
  if (!DIRECT_JID.test(key.remoteJid || '')) return null;
  const message_text = m.message.conversation || m.message.extendedTextMessage?.text || '';
  if (!message_text) return null;

  // remoteJid is a matched string by the time we get here. senderPn is the sender's real
  // number, but it is optional and only trusted when it is actually a string — for an @lid
  // sender remoteJid holds a LID, which is not a phone number and cannot be called, and a
  // staff_alert promises the patient a callback. LIDs also rotate, which splits one patient
  // across lead rows when used as the identity.
  const identity = typeof key.senderPn === 'string' ? key.senderPn : key.remoteJid;

  return {
    phone_number: identity.split('@')[0],
    // replies route here: @lid senders are NOT reachable at `${digits}@s.whatsapp.net`
    jid: key.remoteJid,
    message_text,
  };
}
