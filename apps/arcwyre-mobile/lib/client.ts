/**
 * Signed requests to the ARCWYRE Drive desktop phone link. Transport, clock
 * and randomness are injected so the same code runs in the app and in Node
 * end-to-end tests against the real Rust bridge.
 */
import { signRequest, verifyResponse, type Pairing } from './protocol.ts';

export interface ClientDeps {
  fetch: typeof fetch;
  nowUnix: () => number;
  randomBytes: (n: number) => Uint8Array;
  timeoutMs?: number;
}

export class LinkError extends Error {
  code: string;
  status: number;
  constructor(code: string, message: string, status = 0) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

const FRIENDLY: Record<string, string> = {
  pairing_expired: 'The phone link on the desktop has closed. Start a new one and pair again.',
  unknown_session: 'The desktop does not recognise this phone. Pair again.',
  bad_signature: 'The desktop refused the request signature. Pair again.',
  clock_skew: "This phone's clock is more than two minutes off the desktop's. Fix the time and retry.",
  replayed_request: 'That request was already handled.',
  proposal_rejected: 'The desktop refused this proposal.',
};

function baseUrls(pairing: Pairing): string[] {
  return pairing.hosts.map((host) => `http://${host}:${pairing.port}`);
}

export async function linkRequest<T>(
  pairing: Pairing,
  method: 'GET' | 'POST',
  path: string,
  payload: unknown,
  deps: ClientDeps,
): Promise<T> {
  if (deps.nowUnix() > pairing.expiresAtUnix) {
    throw new LinkError('pairing_expired', FRIENDLY.pairing_expired);
  }
  const bodyText = payload === undefined ? '' : JSON.stringify(payload);
  let lastNetworkError: unknown = null;
  for (const base of baseUrls(pairing)) {
    // Fresh nonce per attempt: the desktop rejects any nonce it has seen.
    const signed = signRequest(pairing, method, path, bodyText, deps.nowUnix(), deps.randomBytes);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), deps.timeoutMs ?? 8000);
    let response: Response;
    let raw: Uint8Array;
    try {
      response = await deps.fetch(`${base}${path}`, {
        method,
        headers: signed.headers,
        body: method === 'POST' ? bodyText : undefined,
        signal: controller.signal,
      });
      // The timeout covers the body too: a link that stalls after the
      // headers must still fail within the configured time.
      raw = new Uint8Array(await response.arrayBuffer());
    } catch (error) {
      lastNetworkError = error;
      continue;
    } finally {
      clearTimeout(timer);
    }
    const signature = response.headers.get('x-arcwyre-response-signature');
    let parsed: any = null;
    try {
      parsed = JSON.parse(new TextDecoder().decode(raw));
    } catch {
      parsed = null;
    }
    if (!signature) {
      // Unsigned answers are only ever refusals that happen before the
      // desktop trusts the request; never use their content as data.
      const code = typeof parsed?.error === 'string' ? parsed.error : 'unsigned_response';
      throw new LinkError(code, FRIENDLY[code] ?? 'The desktop refused the request.', response.status);
    }
    if (!verifyResponse(pairing, signed.nonce, response.status, raw, signature)) {
      throw new LinkError('tampered_response', 'The answer did not come from the paired desktop, or it was changed on the way.', response.status);
    }
    if (!response.ok || parsed?.ok !== true) {
      const code = typeof parsed?.error === 'string' ? parsed.error : 'request_failed';
      const detail = typeof parsed?.detail === 'string' ? parsed.detail : '';
      throw new LinkError(code, FRIENDLY[code] ? `${FRIENDLY[code]} ${detail}`.trim() : detail || 'The desktop could not complete the request.', response.status);
    }
    return parsed.data as T;
  }
  throw new LinkError(
    'unreachable',
    `Cannot reach the desktop at ${baseUrls(pairing).join(' or ')}. Check that both devices are on the same Wi-Fi and the phone link is still open.${lastNetworkError instanceof Error ? ` (${lastNetworkError.message})` : ''}`,
  );
}
