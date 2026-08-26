-- Replies must be addressed to the exact JID the message came from.
-- @lid senders are not reachable at `${phone_number}@s.whatsapp.net`, so the digits
-- alone are not enough to route a reply. phone_number stays the CRM-facing field.
ALTER TABLE leads ADD COLUMN IF NOT EXISTS sender_jid text;
