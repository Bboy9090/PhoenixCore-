/**
 * The request timeout must cover the response body, not only the headers.
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { LinkError, linkRequest } from '../lib/client.ts';
import type { Pairing } from '../lib/protocol.ts';

const pairing: Pairing = {
  sessionId: 'awd-test',
  hosts: ['127.0.0.1'],
  port: 9,
  secretHex: '00'.repeat(32),
  issuedAtUnix: 0,
  expiresAtUnix: Number.MAX_SAFE_INTEGER,
  scopes: ['plan:read'],
};

test('a body that stalls after the headers times out', async () => {
  // Headers arrive at once; the body never finishes unless the request is aborted.
  const stalledFetch = (async (_url: string, init: RequestInit) => ({
    ok: true,
    status: 200,
    headers: new Headers({ 'x-arcwyre-response-signature': 'x' }),
    arrayBuffer: () =>
      new Promise<ArrayBuffer>((_resolve, reject) => {
        init.signal?.addEventListener('abort', () => reject(new Error('aborted')));
      }),
  })) as unknown as typeof fetch;
  const started = Date.now();
  await assert.rejects(
    linkRequest(pairing, 'GET', '/v1/status', undefined, {
      fetch: stalledFetch,
      nowUnix: () => Math.floor(Date.now() / 1000),
      randomBytes: (n) => new Uint8Array(randomBytes(n)),
      timeoutMs: 50,
    }),
    (error: unknown) => error instanceof LinkError && error.code === 'unreachable',
  );
  assert.ok(Date.now() - started < 5000);
});
