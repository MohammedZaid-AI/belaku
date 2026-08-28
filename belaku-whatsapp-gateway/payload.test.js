import assert from 'node:assert/strict';
import { test } from 'node:test';

import { inboundPayload } from './payload.js';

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
