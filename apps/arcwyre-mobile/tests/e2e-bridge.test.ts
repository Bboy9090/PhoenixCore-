/**
 * End-to-end: the phone client against the real Rust phone-link bridge.
 * Run with ARCWYRE_BRIDGE_HARNESS=/path/to/binary that starts a bridge on
 * 127.0.0.1 and prints the pairing code then the verification number.
 * Skipped when the harness is not provided.
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { createInterface } from 'node:readline';
import { decodePairingCode, verificationCode } from '../lib/protocol.ts';
import { LinkError, linkRequest, type ClientDeps } from '../lib/client.ts';

const harness = process.env.ARCWYRE_BRIDGE_HARNESS;

test('phone client talks to the real desktop bridge', { skip: !harness }, async () => {
  const child = spawn(harness!, [], { stdio: ['ignore', 'pipe', 'inherit'] });
  try {
    const lines = createInterface({ input: child.stdout! })[Symbol.asyncIterator]();
    const code = (await lines.next()).value as string;
    const desktopNumber = (await lines.next()).value as string;
    const now = () => Math.floor(Date.now() / 1000);
    const pairing = decodePairingCode(code, now());
    assert.equal(verificationCode(pairing.secretHex), desktopNumber, 'both screens show the same number');

    const deps: ClientDeps = { fetch, nowUnix: now, randomBytes: (n) => new Uint8Array(randomBytes(n)) };
    const status = await linkRequest<any>(pairing, 'GET', '/v1/status', undefined, deps);
    assert.equal(status.product, 'ARCWYRE Drive');
    assert.equal(status.desktop_write_confirmation_mandatory, true);

    const targets = await linkRequest<any>(pairing, 'GET', '/v1/media-targets', undefined, deps);
    assert.equal(targets.devices[0].drive_path, '/dev/sdz');

    const catalog = await linkRequest<any>(pairing, 'GET', '/v1/catalog', undefined, deps);
    assert.ok(catalog.entries.length > 0);
    const entry = catalog.entries[0];

    const guide = await linkRequest<any>(pairing, 'POST', '/v1/guide', {
      target_model: 'Dell Latitude 7490', target_arch: entry.supported_architectures[0], catalog_entry_id: entry.id,
    }, deps);
    assert.equal(guide.catalog_entry_id, entry.id);
    assert.equal(guide.offline_capable, true);

    const proposal = await linkRequest<any>(pairing, 'POST', '/v1/proposals', {
      kind: 'media_build', catalog_entry_id: entry.id, target_drive_path: '/dev/sdz', note: 'e2e',
    }, deps);
    assert.equal(proposal.accepted_for_review, true);
    assert.equal(proposal.proposal.desktop_confirmation_required, true);

    await assert.rejects(
      linkRequest(pairing, 'POST', '/v1/proposals', { kind: 'format_media', target_drive_path: '/dev/sdz' }, deps),
      (error: unknown) => error instanceof LinkError && error.code === 'proposal_rejected',
    );

    const forged = { ...pairing, secretHex: 'ff'.repeat(32) };
    await assert.rejects(
      linkRequest(forged, 'GET', '/v1/status', undefined, deps),
      (error: unknown) => error instanceof LinkError && error.code === 'bad_signature' && error.status === 401,
    );

    const skewed: ClientDeps = { ...deps, nowUnix: () => now() - 600 };
    await assert.rejects(
      linkRequest(pairing, 'GET', '/v1/status', undefined, skewed),
      (error: unknown) => error instanceof LinkError && error.code === 'clock_skew',
    );
  } finally {
    child.kill();
  }
});
