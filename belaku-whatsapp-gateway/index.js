import express from 'express';
import pino from 'pino';
import qrcode from 'qrcode-terminal';
import makeWASocket, {
  useMultiFileAuthState,
  DisconnectReason,
  downloadMediaMessage,
} from '@whiskeysockets/baileys';

import { inboundPayload, VOICE_MAX_SECONDS } from './payload.js';

const PORT = process.env.PORT || 3000;
const BACKEND_WEBHOOK_URL = process.env.BACKEND_WEBHOOK_URL;
const BACKEND_URL = process.env.BACKEND_URL;
const AUTH_DIR = process.env.WHATSAPP_AUTH_DIR || './auth';

// LOG_LEVEL=debug to see every message that arrives, including the ones we ignore
const log = pino({ level: process.env.LOG_LEVEL || 'info' }).child({ svc: 'gateway' });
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
    // logged before any filtering: without this, a handler that ignores everything and a
    // handler that never fires look identical from the outside (both log nothing at all)
    log.info({ type, count: messages?.length ?? 0 }, 'messages.upsert');
    if (type !== 'notify') return;

    for (const m of messages) {
      let payload;
      try {
        payload = inboundPayload(m);
      } catch (e) {
        // a throw here would otherwise abort the whole batch with no trace
        log.error(
          {
            err: e.stack,
            key: m?.key,
            messageType: typeof m?.message,
            messageKeys: m?.message ? Object.keys(m.message) : null,
          },
          'inboundPayload threw',
        );
        continue;
      }
      if (!payload) {
        log.debug(
          { key: m?.key, messageKeys: m?.message ? Object.keys(m.message) : null },
          'ignored',
        );
        continue;
      }

      if (payload.voice) {
        // audio_base64 stays null on refusal or failure; the backend replies to the
        // patient either way, so a voice note is never silently dropped.
        payload.audio_base64 = null;
        if (payload.voice.seconds > VOICE_MAX_SECONDS) {
          log.warn({ seconds: payload.voice.seconds }, 'voice note too long, not downloading');
        } else {
          try {
            const buf = await downloadMediaMessage(m, 'buffer', {});
            payload.audio_base64 = buf.toString('base64');
            log.info({ seconds: payload.voice.seconds, bytes: buf.length }, 'voice note downloaded');
          } catch (e) {
            log.error({ err: e.message }, 'voice note download failed');
          }
        }
      }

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
