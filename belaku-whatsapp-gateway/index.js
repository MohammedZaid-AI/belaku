import express from 'express';
import pino from 'pino';
import qrcode from 'qrcode-terminal';
import makeWASocket, { useMultiFileAuthState, DisconnectReason } from '@whiskeysockets/baileys';

const PORT = process.env.PORT || 3000;
const BACKEND_WEBHOOK_URL = process.env.BACKEND_WEBHOOK_URL;
const BACKEND_URL = process.env.BACKEND_URL;
const AUTH_DIR = process.env.WHATSAPP_AUTH_DIR || './auth';

const DIRECT_JID = /@(s\.whatsapp\.net|lid)$/;

const log = pino().child({ svc: 'gateway' });
let sock = null;

async function connectWhatsApp() {
  const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
  sock = makeWASocket({ auth: state, logger: pino({ level: 'silent' }) });

  sock.ev.on('creds.update', saveCreds);

  sock.ev.on('connection.update', ({ connection, lastDisconnect, qr }) => {
    if (qr) qrcode.generate(qr, { small: true });
    if (connection === 'open') log.info('whatsapp connected');
    if (connection === 'close') {
      const code = lastDisconnect?.error?.output?.statusCode;
      log.warn({ code }, 'whatsapp disconnected');
      if (code !== DisconnectReason.loggedOut) connectWhatsApp();
    }
  });

  sock.ev.on('messages.upsert', async ({ messages, type }) => {
    if (type !== 'notify') return;
    for (const m of messages) {
      if (m.key.fromMe || !m.message) continue;
      // allowlist: everything else (@g.us groups, @broadcast status, @newsletter) is ignored
      if (!DIRECT_JID.test(m.key.remoteJid || '')) continue;
      const payload = {
        // digits are the human-readable CRM field; jid is what replies must be addressed to
        // (@lid senders are NOT reachable at `${digits}@s.whatsapp.net`)
        phone_number: m.key.remoteJid.split('@')[0],
        jid: m.key.remoteJid,
        message_text: m.message.conversation || m.message.extendedTextMessage?.text || '',
      };
      if (!payload.message_text) continue;
      try {
        const r = await fetch(BACKEND_WEBHOOK_URL, {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify(payload),
        });
        log.info({ status: r.status, from: payload.phone_number }, 'forwarded to backend');
      } catch (e) {
        log.error({ err: e.message }, 'forward failed');
      }
    }
  });
}

const app = express();
app.use(express.json());

app.get('/health', (_req, res) => res.json({ ok: true, service: 'gateway', whatsapp: !!sock?.user }));

// backend -> gateway
app.post('/send', async (req, res) => {
  const { to, text } = req.body || {};
  if (!to || !text) return res.status(400).json({ error: 'to and text required' });
  if (!sock?.user) return res.status(503).json({ error: 'whatsapp not connected' });
  const jid = to.includes('@') ? to : `${to.replace(/\D/g, '')}@s.whatsapp.net`;
  const sent = await sock.sendMessage(jid, { text });
  res.json({ ok: true, message_id: sent?.key?.id });
});

// connectivity check: gateway -> backend
app.get('/ping-backend', async (_req, res) => {
  try {
    const r = await fetch(`${BACKEND_URL}/health`);
    res.json({ ok: r.ok, backend: await r.json() });
  } catch (e) {
    res.status(502).json({ ok: false, error: e.message });
  }
});

app.listen(PORT, () => log.info(`gateway on :${PORT}`));
connectWhatsApp().catch((e) => log.error({ err: e.message }, 'baileys init failed'));
