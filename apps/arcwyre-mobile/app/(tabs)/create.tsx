import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { TextInput } from 'react-native';
import { router, useFocusEffect, useLocalSearchParams } from 'expo-router';
import { Button, Card, Choice, H, Notice, P, Pill, Screen } from '../../components/ui';
import { errorText, useLink } from '../../lib/link';
import { C, R } from '../../lib/theme';
import type { MediaTarget } from './drives';

export interface CatalogEntry {
  id: string;
  name: string;
  family: string;
  version: string;
  supported_architectures: string[];
  publisher: string;
  minimum_media_gb: number;
  requires_dedicated_media: boolean;
  release_status: string;
  eol_warning?: string | null;
  known_limitations: string[];
}

const FAMILY_LABEL: Record<string, string> = { windows: 'Windows', macos: 'macOS', linux: 'Linux', chromeos: 'ChromeOS', rescue: 'Rescue' };

export default function CreateScreen() {
  const params = useLocalSearchParams<{ families?: string; drive?: string }>();
  const { pairing, request } = useLink();
  const [catalog, setCatalog] = useState<CatalogEntry[] | null>(null);
  const [targets, setTargets] = useState<MediaTarget[] | null>(null);
  const [family, setFamily] = useState<string | null>(null);
  const [entryId, setEntryId] = useState<string | null>(null);
  const [drive, setDrive] = useState<string | null>(params.drive ?? null);
  const [note, setNote] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [sent, setSent] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Catalog, drives and choices belong to one desktop session. Start over when
  // the pairing changes and ignore answers that belong to an older session, so a
  // drive from one computer can never be sent to another.
  const session = pairing?.sessionId ?? null;
  const sessionRef = useRef(session);
  useEffect(() => {
    if (sessionRef.current === session) return;
    sessionRef.current = session;
    setCatalog(null);
    setTargets(null);
    setFamily(null);
    setEntryId(null);
    setDrive(null);
    setSent(null);
    setError(null);
  }, [session]);

  const load = useCallback(async () => {
    if (!pairing) return;
    const asked = pairing.sessionId;
    const current = () => sessionRef.current === asked;
    setError(null);
    try {
      const data = await request<{ entries: CatalogEntry[] }>('GET', '/v1/catalog');
      if (!current()) return;
      setCatalog(data.entries);
      const media = await request<{ devices: MediaTarget[] }>('GET', '/v1/media-targets');
      if (!current()) return;
      setTargets((media.devices ?? []).filter((d) => d.is_eligible));
    } catch (e) {
      if (current()) setError(errorText(e));
    }
  }, [pairing, request]);

  // Drives come and go: list them again whenever this tab is shown or handed a
  // drive from the Drives tab, so a newly plugged-in drive can be chosen.
  const loadTargets = useCallback(async () => {
    if (!pairing) return;
    const asked = pairing.sessionId;
    try {
      const media = await request<{ devices: MediaTarget[] }>('GET', '/v1/media-targets');
      if (sessionRef.current === asked) setTargets((media.devices ?? []).filter((d) => d.is_eligible));
    } catch (e) {
      if (sessionRef.current === asked) setError(errorText(e));
    }
  }, [pairing, request]);

  useEffect(() => { load(); }, [load]);
  useFocusEffect(useCallback(() => { if (catalog) loadTargets(); }, [catalog, loadTargets]));
  useEffect(() => {
    if (params.drive) {
      setDrive(params.drive);
      loadTargets();
    }
  }, [params.drive, loadTargets]);

  const suggested = useMemo(() => (params.families ?? '').split(',').filter(Boolean), [params.families]);
  const families = useMemo(() => {
    const all = Array.from(new Set((catalog ?? []).map((e) => e.family)));
    return all.sort((a, b) => Number(suggested.includes(b)) - Number(suggested.includes(a)));
  }, [catalog, suggested]);
  const entries = (catalog ?? []).filter((e) => e.family === family);
  const entry = catalog?.find((e) => e.id === entryId) ?? null;

  async function send() {
    // Only a drive this desktop just listed as eligible can be proposed.
    if (drive && !(targets ?? []).some((t) => t.drive_path === drive)) {
      setDrive(null);
      setError('That drive is not in this computer\'s list. Choose a drive again.');
      return;
    }
    const asked = sessionRef.current;
    setBusy(true);
    setError(null);
    try {
      await request('POST', '/v1/proposals', {
        kind: 'media_build',
        catalog_entry_id: entryId,
        target_drive_path: drive,
        note: note.trim() || null,
      });
      if (sessionRef.current === asked) setSent(`${entry?.name ?? entryId}${drive ? ` → ${drive}` : ''}`);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  if (!pairing) {
    return (
      <Screen eyebrow="PLAN ON THE PHONE" title="Create media">
        <P muted>Pair with ARCWYRE Drive to pick an image and a USB drive, then send the plan to the computer.</P>
        <Button label="Pair with desktop" onPress={() => router.push('/pair')} />
      </Screen>
    );
  }

  if (sent) {
    return (
      <Screen eyebrow="SENT TO DESKTOP" title="Finish on the computer">
        <Card tone="blue">
          <Pill label="IN THE DESKTOP INBOX" tone="good" />
          <H>{sent}</H>
        </Card>
        <Card>
          <H>On the computer</H>
          <P>1. Phone Link → Proposals → Review in Media Builder.</P>
          <P>2. Choose the downloaded image file. ARCWYRE Drive checks its layout and hash.</P>
          <P>3. Generate the plan, then Prepare Safe-Device Write. The drive is scanned again.</P>
          <P>4. Type the authorization phrase shown on the desktop and confirm. Nothing is written before this.</P>
        </Card>
        <Button label="Plan another" kind="secondary" onPress={() => { setSent(null); setEntryId(null); setNote(''); }} />
      </Screen>
    );
  }

  return (
    <Screen eyebrow="PLAN ON THE PHONE" title="Create media">
      {error ? <Notice text={error} /> : null}
      {!catalog ? <Button label="Load catalog" kind="secondary" onPress={load} /> : null}
      {catalog ? (
        <Card>
          <H>1 · Operating system</H>
          {families.map((f) => (
            <Choice key={f} label={FAMILY_LABEL[f] ?? f} detail={suggested.includes(f) ? 'Suggested by your diagnosis' : undefined} selected={family === f} onPress={() => { setFamily(f); setEntryId(null); }} />
          ))}
        </Card>
      ) : null}
      {family ? (
        <Card>
          <H>2 · Image</H>
          {entries.map((e) => (
            <Choice
              key={e.id}
              label={`${e.name} ${e.version}`}
              detail={`${e.publisher} · ${e.supported_architectures.join(', ')} · ${e.minimum_media_gb} GB+ USB${e.eol_warning ? ' · ' + e.eol_warning : ''}`}
              selected={entryId === e.id}
              onPress={() => setEntryId(e.id)}
            />
          ))}
        </Card>
      ) : null}
      {entry ? (
        <Card>
          <H>3 · USB drive on the computer</H>
          {targets && targets.length === 0 ? <P muted>No usable USB drive is plugged into the computer. You can still send the plan and pick the drive on the desktop.</P> : null}
          {targets?.map((t) => (
            <Choice key={t.drive_path} label={t.display_name} detail={`${t.drive_path} · ${t.size_human}`} selected={drive === t.drive_path} onPress={() => setDrive(drive === t.drive_path ? null : t.drive_path)} />
          ))}
          <Button label="Refresh drives" kind="quiet" onPress={loadTargets} />
          {entry.known_limitations.slice(0, 3).map((l) => <P key={l} small muted>• {l}</P>)}
          <TextInput
            value={note}
            onChangeText={setNote}
            placeholder="Note for the desktop (optional), e.g. customer laptop model"
            placeholderTextColor={C.faint}
            maxLength={600}
            style={{ color: C.ink, borderColor: C.line, borderWidth: 1, borderRadius: R.sm, padding: 12, backgroundColor: C.bg }}
          />
          <Button label="Send plan to desktop" onPress={send} busy={busy} />
          <P small muted>This sends a plan for review. The drive is erased only after you confirm on the computer.</P>
        </Card>
      ) : null}
    </Screen>
  );
}
