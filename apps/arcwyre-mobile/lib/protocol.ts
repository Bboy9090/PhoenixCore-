/**
 * ARCWYRE Drive phone-link protocol (client side).
 *
 * Mirrors apps/phoenix-key/src-tauri/src/companion_bridge.rs byte for byte:
 * pairing-code decoding, the verification number, request signing and
 * response-signature checks. Pure TypeScript so it runs the same in Hermes,
 * Node tests and the browser.
 */

export const PAIRING_SCHEMA = 'arcwyre_drive.companion_pairing.v1';
export const PAIRING_CODE_PREFIX = 'ARCWYRE1:';
const REQUEST_TAG = 'ARCWYRE-COMPANION-V1';
const RESPONSE_TAG = 'ARCWYRE-COMPANION-V1-RESPONSE';

export interface Pairing {
  sessionId: string;
  hosts: string[];
  port: number;
  secretHex: string;
  issuedAtUnix: number;
  expiresAtUnix: number;
  scopes: string[];
}

// ─── SHA-256 / HMAC-SHA256 ───────────────────────────────────────────────────

const K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

export function sha256(data: Uint8Array): Uint8Array {
  const h = new Uint32Array([
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
  ]);
  const bitLength = data.length * 8;
  const padded = new Uint8Array(((data.length + 9 + 63) >> 6) << 6);
  padded.set(data);
  padded[data.length] = 0x80;
  const view = new DataView(padded.buffer);
  view.setUint32(padded.length - 8, Math.floor(bitLength / 0x100000000));
  view.setUint32(padded.length - 4, bitLength >>> 0);
  const w = new Uint32Array(64);
  for (let offset = 0; offset < padded.length; offset += 64) {
    for (let i = 0; i < 16; i++) w[i] = view.getUint32(offset + i * 4);
    for (let i = 16; i < 64; i++) {
      const a = w[i - 15], b = w[i - 2];
      const s0 = ((a >>> 7) | (a << 25)) ^ ((a >>> 18) | (a << 14)) ^ (a >>> 3);
      const s1 = ((b >>> 17) | (b << 15)) ^ ((b >>> 19) | (b << 13)) ^ (b >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    let [a, b, c, d, e, f, g, hh] = h;
    for (let i = 0; i < 64; i++) {
      const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
      const ch = (e & f) ^ (~e & g);
      const t1 = (hh + S1 + ch + K[i] + w[i]) >>> 0;
      const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const t2 = (S0 + maj) >>> 0;
      hh = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    h[0] = (h[0] + a) >>> 0; h[1] = (h[1] + b) >>> 0; h[2] = (h[2] + c) >>> 0; h[3] = (h[3] + d) >>> 0;
    h[4] = (h[4] + e) >>> 0; h[5] = (h[5] + f) >>> 0; h[6] = (h[6] + g) >>> 0; h[7] = (h[7] + hh) >>> 0;
  }
  const out = new Uint8Array(32);
  const outView = new DataView(out.buffer);
  h.forEach((word, i) => outView.setUint32(i * 4, word));
  return out;
}

export function hmacSha256(key: Uint8Array, message: Uint8Array): Uint8Array {
  let block = key.length > 64 ? sha256(key) : key;
  const padded = new Uint8Array(64);
  padded.set(block);
  const inner = new Uint8Array(64 + message.length);
  const outer = new Uint8Array(64 + 32);
  for (let i = 0; i < 64; i++) {
    inner[i] = padded[i] ^ 0x36;
    outer[i] = padded[i] ^ 0x5c;
  }
  inner.set(message, 64);
  outer.set(sha256(inner), 64);
  return sha256(outer);
}

// ─── Encoding helpers ────────────────────────────────────────────────────────

const utf8 = (text: string) => new TextEncoder().encode(text);

export function toHex(bytes: Uint8Array): string {
  let out = '';
  for (const b of bytes) out += b.toString(16).padStart(2, '0');
  return out;
}

export function fromHex(hex: string): Uint8Array {
  if (!/^(?:[0-9a-fA-F]{2})*$/.test(hex)) throw new Error('invalid hex');
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  return out;
}

const B64URL = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';

export function fromBase64Url(text: string): Uint8Array {
  const out: number[] = [];
  let bits = 0;
  let count = 0;
  for (const ch of text) {
    const value = B64URL.indexOf(ch);
    if (value < 0) throw new Error('invalid pairing code character');
    bits = (bits << 6) | value;
    count += 6;
    if (count >= 8) {
      count -= 8;
      out.push((bits >> count) & 0xff);
      bits &= (1 << count) - 1;
    }
  }
  return new Uint8Array(out);
}

export const sha256Hex = (bytes: Uint8Array) => toHex(sha256(bytes));
export const hmacHex = (secretHex: string, text: string) => toHex(hmacSha256(fromHex(secretHex), utf8(text)));

// ─── Pairing ─────────────────────────────────────────────────────────────────

export function decodePairingCode(raw: string, nowUnix: number): Pairing {
  const code = raw.trim();
  if (!code.startsWith(PAIRING_CODE_PREFIX)) {
    throw new Error('This is not an ARCWYRE Drive pairing code.');
  }
  let payload: any;
  try {
    payload = JSON.parse(new TextDecoder().decode(fromBase64Url(code.slice(PAIRING_CODE_PREFIX.length))));
  } catch {
    throw new Error('The pairing code is damaged. Show a fresh code on the desktop.');
  }
  if (payload?.schema !== PAIRING_SCHEMA) throw new Error('Unsupported pairing code version.');
  const hosts = Array.isArray(payload.hosts) ? payload.hosts.filter((h: unknown) => typeof h === 'string' && h.length > 0 && h.length < 64) : [];
  const port = Number(payload.port);
  const secretHex = String(payload.secret ?? '');
  const sessionId = String(payload.session_id ?? '');
  if (!/^awd-[0-9a-f]{24}$/.test(sessionId) || !/^[0-9a-f]{64}$/.test(secretHex) || hosts.length === 0 || !Number.isInteger(port) || port <= 0 || port > 65535) {
    throw new Error('The pairing code is incomplete.');
  }
  const expiresAtUnix = Number(payload.expires_at_unix);
  if (!Number.isFinite(expiresAtUnix) || expiresAtUnix <= nowUnix) {
    throw new Error('This pairing code has expired. Start a new phone link on the desktop.');
  }
  return {
    sessionId,
    hosts,
    port,
    secretHex,
    issuedAtUnix: Number(payload.issued_at_unix) || nowUnix,
    expiresAtUnix,
    scopes: Array.isArray(payload.scopes) ? payload.scopes.map(String) : [],
  };
}

/** Six digits that must match the number on the desktop screen. */
export function verificationCode(secretHex: string): string {
  const mac = hmacHex(secretHex, 'ARCWYRE-COMPANION-VERIFY');
  return String(parseInt(mac.slice(0, 8), 16) % 1_000_000).padStart(6, '0');
}

// ─── Request signing ─────────────────────────────────────────────────────────

export function requestSigningInput(method: string, path: string, timestamp: number, nonce: string, body: Uint8Array): string {
  return `${REQUEST_TAG}\n${method.toUpperCase()}\n${path}\n${timestamp}\n${nonce}\n${sha256Hex(body)}`;
}

export function responseSigningInput(nonce: string, status: number, body: Uint8Array): string {
  return `${RESPONSE_TAG}\n${nonce}\n${status}\n${sha256Hex(body)}`;
}

export interface SignedRequest {
  headers: Record<string, string>;
  body: Uint8Array;
  nonce: string;
}

export function signRequest(
  pairing: Pairing,
  method: string,
  path: string,
  bodyText: string,
  nowUnix: number,
  randomBytes: (n: number) => Uint8Array,
): SignedRequest {
  const body = utf8(bodyText);
  const nonce = toHex(randomBytes(16));
  const signature = hmacHex(pairing.secretHex, requestSigningInput(method, path, nowUnix, nonce, body));
  const headers: Record<string, string> = {
    'X-Arcwyre-Session': pairing.sessionId,
    'X-Arcwyre-Timestamp': String(nowUnix),
    'X-Arcwyre-Nonce': nonce,
    'X-Arcwyre-Signature': signature,
  };
  if (body.length > 0) headers['Content-Type'] = 'application/json';
  return { headers, body, nonce };
}

function constantTimeEqual(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

export function verifyResponse(pairing: Pairing, nonce: string, status: number, body: Uint8Array, signature: string | null): boolean {
  if (!signature) return false;
  const expected = hmacHex(pairing.secretHex, responseSigningInput(nonce, status, body));
  return constantTimeEqual(expected, signature.trim().toLowerCase());
}
