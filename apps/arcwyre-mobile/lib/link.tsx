/**
 * App-wide phone-link state: the stored pairing (in the OS keychain via
 * expo-secure-store), signed requests, and guides saved for offline use.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import * as SecureStore from 'expo-secure-store';
import { getRandomBytes } from 'expo-crypto';
import { File, Paths } from 'expo-file-system';
import { decodePairingCode, verificationCode, type Pairing } from './protocol';
import { LinkError, linkRequest, type ClientDeps } from './client';

const PAIRING_KEY = 'arcwyre.pairing.v1';
const nowUnix = () => Math.floor(Date.now() / 1000);
const deps: ClientDeps = { fetch: (...args) => fetch(...args), nowUnix, randomBytes: getRandomBytes };

export interface SavedGuide {
  saved_at_unix: number;
  guide: any;
  /** In memory only: false when this guide could not be written to storage. */
  persisted?: boolean;
}

interface LinkState {
  pairing: Pairing | null;
  verification: string | null;
  loaded: boolean;
  pair: (code: string) => Promise<void>;
  forget: () => Promise<void>;
  /** timeoutMs: for slow desktop work (default 8 s). */
  request: <T>(method: 'GET' | 'POST', path: string, payload?: unknown, options?: { timeoutMs?: number }) => Promise<T>;
  guides: SavedGuide[];
  /** Set when the saved guides exist but could not be read; nothing is
   *  written to the guides file while it is set. */
  guidesError: string | null;
  /** Resolves true only if the guide was written to the device's storage. */
  saveGuide: (guide: any) => Promise<boolean>;
  deleteGuide: (index: number) => Promise<boolean>;
}

const Ctx = createContext<LinkState | null>(null);
const guidesFile = () => new File(Paths.document, 'arcwyre-offline-guides.json');

/** A missing file is an empty library. A file that exists but cannot be read
 *  or parsed is an error: the library is then never rewritten, so saved
 *  guides are not replaced by whatever is saved next. */
async function readGuides(): Promise<{ guides: SavedGuide[]; error: string | null }> {
  let file: File;
  try {
    file = guidesFile();
    if (!file.exists) return { guides: [], error: null };
  } catch (e) {
    return { guides: [], error: `saved guides could not be opened (${e instanceof Error ? e.message : String(e)})` };
  }
  try {
    const parsed = JSON.parse(await file.text());
    if (!Array.isArray(parsed)) return { guides: [], error: 'the saved guides file is not in the expected format' };
    return { guides: parsed, error: null };
  } catch (e) {
    return { guides: [], error: `saved guides could not be read (${e instanceof Error ? e.message : String(e)})` };
  }
}

/** Returns false when the guides could not be stored (no storage, disk full):
 *  they then exist only in memory and are gone when the app closes. */
function writeGuides(guides: SavedGuide[]): boolean {
  try {
    const file = guidesFile();
    if (!file.exists) file.create();
    file.write(JSON.stringify(guides.map(({ saved_at_unix, guide }) => ({ saved_at_unix, guide }))));
    return true;
  } catch {
    return false;
  }
}

export function LinkProvider({ children }: { children: ReactNode }) {
  const [pairing, setPairing] = useState<Pairing | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [guides, setGuidesState] = useState<SavedGuide[]>([]);
  const [guidesError, setGuidesErrorState] = useState<string | null>(null);
  // Library changes read and write the latest state through refs, so a save
  // that finishes after an await can never undo a deletion made meanwhile.
  const guidesRef = useRef<SavedGuide[]>([]);
  const guidesErrorRef = useRef<string | null>(null);
  const setGuides = useCallback((next: SavedGuide[]) => {
    guidesRef.current = next;
    setGuidesState(next);
  }, []);
  const setGuidesError = useCallback((next: string | null) => {
    guidesErrorRef.current = next;
    setGuidesErrorState(next);
  }, []);

  useEffect(() => {
    (async () => {
      try {
        const stored = await SecureStore.getItemAsync(PAIRING_KEY);
        if (stored) {
          const parsed: Pairing = JSON.parse(stored);
          if (parsed.expiresAtUnix > nowUnix()) setPairing(parsed);
          else await SecureStore.deleteItemAsync(PAIRING_KEY);
        }
      } catch {
        await SecureStore.deleteItemAsync(PAIRING_KEY).catch(() => undefined);
      }
      const stored = await readGuides();
      setGuides(stored.guides);
      setGuidesError(stored.error);
      setLoaded(true);
    })();
  }, []);

  const pair = useCallback(async (code: string) => {
    const next = decodePairingCode(code, nowUnix());
    try {
      await SecureStore.setItemAsync(PAIRING_KEY, JSON.stringify(next));
    } catch {
      // No keychain (for example the web preview): keep the pairing in memory only.
    }
    setPairing(next);
  }, []);

  const forget = useCallback(async () => {
    await SecureStore.deleteItemAsync(PAIRING_KEY).catch(() => undefined);
    setPairing(null);
  }, []);

  const request = useCallback(async <T,>(method: 'GET' | 'POST', path: string, payload?: unknown, options?: { timeoutMs?: number }) => {
    if (!pairing) throw new LinkError('not_paired', 'Pair with ARCWYRE Drive on your computer first.');
    try {
      return await linkRequest<T>(pairing, method, path, payload, options?.timeoutMs ? { ...deps, timeoutMs: options.timeoutMs } : deps);
    } catch (error) {
      if (error instanceof LinkError && ['pairing_expired', 'unknown_session', 'bad_signature'].includes(error.code)) {
        // Only forget the pairing this request was made with: a late failure
        // from an earlier pairing must not delete a newer one.
        const failed = pairing.sessionId;
        const stored = await SecureStore.getItemAsync(PAIRING_KEY).catch(() => null);
        let storedSession: string | null = null;
        try {
          storedSession = stored ? (JSON.parse(stored) as Pairing).sessionId : null;
        } catch {
          storedSession = null;
        }
        if (storedSession === failed) await SecureStore.deleteItemAsync(PAIRING_KEY).catch(() => undefined);
        setPairing((current) => (current?.sessionId === failed ? null : current));
      }
      throw error;
    }
  }, [pairing]);

  const saveGuide = useCallback(async (guide: any) => {
    const current = guidesRef.current;
    const next = [{ saved_at_unix: nowUnix(), guide }, ...current.filter((g) => g.guide?.guide_sha256 !== guide?.guide_sha256)].slice(0, 20);
    // While the stored library cannot be read, writing would replace it.
    const persisted = guidesErrorRef.current ? false : writeGuides(next);
    // A successful write stores the whole list; a failed one leaves only the
    // new guide unsaved (the earlier file still holds the others).
    const marked = next.map((g, i) => (persisted ? { ...g, persisted: true } : i === 0 ? { ...g, persisted: false } : g));
    setGuides(marked);
    return persisted;
  }, [setGuides]);

  const deleteGuide = useCallback(async (index: number) => {
    const current = guidesRef.current;
    const next = current.filter((_, i) => i !== index);
    const persisted = guidesErrorRef.current ? false : writeGuides(next);
    if (persisted) {
      setGuides(next.map((g) => ({ ...g, persisted: true })));
      return true;
    }
    // The stored file still holds this guide: keep showing it unless it was
    // never stored in the first place.
    if (current[index]?.persisted === false) {
      setGuides(next);
      return true;
    }
    return false;
  }, [setGuides]);

  const value = useMemo<LinkState>(() => ({
    pairing,
    verification: pairing ? verificationCode(pairing.secretHex) : null,
    loaded,
    pair,
    forget,
    request,
    guides,
    guidesError,
    saveGuide,
    deleteGuide,
  }), [pairing, loaded, pair, forget, request, guides, guidesError, saveGuide, deleteGuide]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useLink(): LinkState {
  const value = useContext(Ctx);
  if (!value) throw new Error('useLink must be used inside LinkProvider');
  return value;
}

export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
