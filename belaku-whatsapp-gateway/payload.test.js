import assert from 'node:assert/strict';
import { test } from 'node:test';

import { VOICE_MAX_SECONDS, inboundPayload } from './payload.js';

const msg = (key, text = 'hey') => ({ key, message: { conversation: text } });

test('@lid sender: phone_number comes from senderPn, replies still route to the LID', () => {
  // the reported bug: remoteJid.split('@')[0] put a 15-digit LID in leads.phone_number,
  // so staff had no number to call back on
  const out = inboundPayload(
    msg({ remoteJid: '134363891146864@lid', senderPn: '919876543210@s.whatsapp.net' }),
  );

  assert.equal(out.phone_number, '919876543210');
  assert.equal(out.jid, '134363891146864@lid');
  assert.equal(out.message_text, 'hey');
});

test('no senderPn: falls back to the remoteJid digits', () => {
  const out = inboundPayload(msg({ remoteJid: '919876543210@s.whatsapp.net' }));

  assert.equal(out.phone_number, '919876543210');
  assert.equal(out.jid, '919876543210@s.whatsapp.net');
});

test('ignores our own messages, groups, and anything with no text', () => {
  const cases = [
    msg({ remoteJid: '919876543210@s.whatsapp.net', fromMe: true }),
    msg({ remoteJid: '120363000000000000@g.us' }),
    msg({ remoteJid: 'status@broadcast' }),
    msg({ remoteJid: '919876543210@s.whatsapp.net' }, ''),
    { key: { remoteJid: '919876543210@s.whatsapp.net' }, message: null },
  ];
  for (const m of cases) assert.equal(inboundPayload(m), null, JSON.stringify(m.key));
});

test('senderPn without a usable remoteJid never reaches the split', () => {
  // the JID guard runs first, so `identity.split` can only ever see a matched string
  for (const remoteJid of [undefined, null, '', 'garbage', '123@g.us']) {
    const m = { key: { remoteJid, senderPn: '919876543210@s.whatsapp.net' }, message: { conversation: 'hey' } };
    assert.equal(inboundPayload(m), null, String(remoteJid));
  }
});

test('a message with no recognized text field returns null, never undefined', () => {
  const unrecognized = [
    { imageMessage: { caption: 'x' } },
    { reactionMessage: {} },
    { protocolMessage: {} },
    { extendedTextMessage: {} }, // present but text-less
    {},
  ];
  for (const message of unrecognized) {
    const out = inboundPayload({ key: { remoteJid: '919876543210@s.whatsapp.net' }, message });
    assert.equal(out, null, Object.keys(message).join());
    assert.notEqual(out, undefined);
  }
});

test('a voice note is flagged so the backend transcribes it', () => {
  const out = inboundPayload({
    key: { remoteJid: '134363891146864@lid', senderPn: '919876543210@s.whatsapp.net' },
    message: { audioMessage: { seconds: 7, mimetype: 'audio/ogg; codecs=opus', ptt: true } },
  });

  assert.equal(out.message_text, '', 'no text yet — the backend fills it from the transcript');
  assert.deepEqual(out.voice, { seconds: 7, mimetype: 'audio/ogg; codecs=opus', ptt: true });
  assert.equal(out.phone_number, '919876543210', 'voice notes route like any other message');
  assert.equal(out.jid, '134363891146864@lid');
  // index.js attaches audio_base64 after downloading; payload.js stays socket-free
  assert.equal(out.audio_base64, undefined);
});

test('a long voice note is still forwarded, so the backend can answer it', () => {
  const out = inboundPayload({
    key: { remoteJid: '919876543210@s.whatsapp.net' },
    message: { audioMessage: { seconds: VOICE_MAX_SECONDS + 60, mimetype: 'audio/ogg' } },
  });

  // dropping it here would look to the patient like we ignored them; index.js skips
  // only the *download*, and the backend sends the "keep it shorter" reply
  assert.ok(out, 'must not be filtered out');
  assert.ok(out.voice.seconds > VOICE_MAX_SECONDS);
});

test('an audio message with a caption keeps the text too', () => {
  const out = inboundPayload({
    key: { remoteJid: '919876543210@s.whatsapp.net' },
    message: { conversation: 'listen to this', audioMessage: { seconds: 3 } },
  });

  assert.equal(out.message_text, 'listen to this');
  assert.equal(out.voice.seconds, 3);
});

test('malformed messages return null instead of throwing', () => {
  const hostile = [
    undefined,
    null,
    {},
    { key: null, message: { conversation: 'hey' } },
    { key: {}, message: { conversation: 'hey' } },
    { key: { remoteJid: '1@lid' } },
    // senderPn present but not a string: must fall back rather than blow up on .split
    { key: { remoteJid: '134363891146864@lid', senderPn: { user: '91987' } }, message: { conversation: 'hey' } },
  ];
  for (const m of hostile) {
    assert.doesNotThrow(() => inboundPayload(m), JSON.stringify(m));
  }
  const objectSenderPn = inboundPayload({
    key: { remoteJid: '134363891146864@lid', senderPn: { user: '91987' } },
    message: { conversation: 'hey' },
  });
  assert.equal(objectSenderPn.phone_number, '134363891146864');
});

test('reads extendedTextMessage too (replies and link previews)', () => {
  const out = inboundPayload({
    key: { remoteJid: '919876543210@s.whatsapp.net' },
    message: { extendedTextMessage: { text: 'when are you open?' } },
  });

  assert.equal(out.message_text, 'when are you open?');
});
