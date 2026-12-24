import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHash, createHmac, randomBytes } from 'node:crypto';
import { readFileSync } from 'node:fs';
import {
  PAIRING_CODE_PREFIX,
  decodePairingCode,
  hmacHex,
  requestSigningInput,
  responseSigningInput,
  sha256Hex,
  signRequest,
  verificationCode,
  verifyResponse,
} from '../lib/protocol.ts';

const vectors = JSON.parse(readFileSync(new URL('./bridge-vectors.json', import.meta.url), 'utf8'));

test('sha256 and hmac match node:crypto across lengths', () => {
  for (const length of [0, 1, 55, 56, 63, 64, 65, 119, 1000, 4097]) {
    const data = randomBytes(length);
    assert.equal(sha256Hex(new Uint8Array(data)), createHash('sha256').update(data).digest('hex'), `sha256 len ${length}`);
    const key = randomBytes(length % 100 + 1);
    const text = data.toString('latin1');
    assert.equal(
      hmacHex(key.toString('hex'), text),
      createHmac('sha256', key).update(Buffer.from(text, 'utf8')).digest('hex'),
      `hmac len ${length}`,
    );
  }
});

test('matches the Rust bridge vectors byte for byte', () => {
  const body = new TextEncoder().encode('{"kind":"media_build"}');
  const nonce = '00112233445566778899aabbccddeeff';
  const req = requestSigningInput('POST', '/v1/proposals', 1700000000, nonce, body);
  assert.equal(req, vectors.request_input);
  assert.equal(hmacHex(vectors.secret_hex, req), vectors.request_signature);
  const resp = responseSigningInput(nonce, 202, body);
  assert.equal(resp, vectors.response_input);
  assert.equal(hmacHex(vectors.secret_hex, resp), vectors.response_signature);
  assert.equal(verificationCode(vectors.secret_hex), vectors.verification_code);
});

function makeCode(overrides: Record<string, unknown> = {}) {
  const payload = {
    schema: 'arcwyre_drive.companion_pairing.v1',
    session_id: 'awd-0123456789abcdef01234567',
    hosts: ['192.168.1.20'],
    port: 50123,
    secret: 'ab'.repeat(32),
    issued_at_unix: 1000,
    expires_at_unix: 1600,
    scopes: ['plan:read'],
    ...overrides,
  };
  return PAIRING_CODE_PREFIX + Buffer.from(JSON.stringify(payload)).toString('base64url');
}

test('decodes valid pairing codes and refuses bad ones', () => {
  const pairing = decodePairingCode(makeCode(), 1100);
  assert.equal(pairing.port, 50123);
  assert.deepEqual(pairing.hosts, ['192.168.1.20']);
  assert.throws(() => decodePairingCode(makeCode(), 1700), /expired/);
  assert.throws(() => decodePairingCode('hello', 1100), /not an ARCWYRE/);
  assert.throws(() => decodePairingCode(PAIRING_CODE_PREFIX + '!!!', 1100), /damaged/);
  assert.throws(() => decodePairingCode(makeCode({ secret: 'short' }), 1100), /incomplete/);
  assert.throws(() => decodePairingCode(makeCode({ schema: 'other' }), 1100), /version/);
  assert.throws(() => decodePairingCode(makeCode({ hosts: [] }), 1100), /incomplete/);
});

test('signed requests verify and tampered responses do not', () => {
  const pairing = decodePairingCode(makeCode(), 1100);
  const signed = signRequest(pairing, 'GET', '/v1/status', '', 1100, (n) => new Uint8Array(randomBytes(n)));
  assert.equal(signed.nonce.length, 32);
  assert.equal(
    signed.headers['X-Arcwyre-Signature'],
    hmacHex(pairing.secretHex, requestSigningInput('GET', '/v1/status', 1100, signed.nonce, new Uint8Array())),
  );
  const body = new TextEncoder().encode('{"ok":true}');
  const good = hmacHex(pairing.secretHex, responseSigningInput(signed.nonce, 200, body));
  assert.ok(verifyResponse(pairing, signed.nonce, 200, body, good));
  assert.ok(!verifyResponse(pairing, signed.nonce, 201, body, good));
  assert.ok(!verifyResponse(pairing, signed.nonce, 200, new TextEncoder().encode('{"ok":false}'), good));
  assert.ok(!verifyResponse(pairing, signed.nonce, 200, body, null));
});
