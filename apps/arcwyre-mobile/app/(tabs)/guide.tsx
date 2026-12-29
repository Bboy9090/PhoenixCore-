import { useCallback, useEffect, useMemo, useState } from 'react';
import { Text, TextInput, View } from 'react-native';
import { useLocalSearchParams } from 'expo-router';
import { Button, Card, Choice, H, Notice, P, Pill, Row, Screen } from '../../components/ui';
import { errorText, useLink } from '../../lib/link';
import { C, R } from '../../lib/theme';
import type { CatalogEntry } from './create';

function GuideView({ guide, persisted }: { guide: any; persisted: boolean }) {
  const section = (title: string, items: string[] | undefined) => items && items.length > 0 ? (
    <Card>
      <H>{title}</H>
      {items.map((item) => <Text key={item} style={{ color: C.ink, lineHeight: 20 }}>{item}</Text>)}
    </Card>
  ) : null;
  return (
    <>
      <Card tone="blue">
        {persisted
          ? <Pill label="SAVED FOR OFFLINE USE" tone="good" />
          : <Pill label="NOT SAVED: GONE WHEN THE APP CLOSES" tone="danger" />}
        <H>{guide.os_name} on {guide.target_model}</H>
        <Row label="Architecture" value={guide.target_arch} />
        <Row label="USB size" value={`${guide.minimum_media_gb} GB or larger${guide.dedicated_media_required ? ', dedicated' : ''}`} />
        <Row label="Official source" value={guide.official_download_url} />
      </Card>
      {section('Starting from the USB drive', guide.boot_selection_guidance)}
      {section('Recovery steps', guide.recovery_steps)}
      {section('After it starts', guide.post_boot_verification_checklist)}
      {section('Known limits', guide.known_limitations)}
      <P small muted>{guide.documentation_only_warning}</P>
    </>
  );
}

export default function GuideScreen() {
  const params = useLocalSearchParams<{ families?: string }>();
  const { pairing, request, guides, guidesError, saveGuide, deleteGuide } = useLink();
  const [catalog, setCatalog] = useState<CatalogEntry[] | null>(null);
  const [model, setModel] = useState('');
  const [arch, setArch] = useState('x86_64');
  const [entryId, setEntryId] = useState<string | null>(null);
  const [open, setOpen] = useState<{ guide: any; persisted: boolean } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    if (!pairing) return;
    try {
      setCatalog((await request<{ entries: CatalogEntry[] }>('GET', '/v1/catalog')).entries);
    } catch (e) {
      setError(errorText(e));
    }
  }, [pairing, request]);
  useEffect(() => { load(); }, [load]);

  const suggested = useMemo(() => (params.families ?? '').split(',').filter(Boolean), [params.families]);
  const choices = (catalog ?? [])
    .filter((e) => e.supported_architectures.includes(arch))
    .sort((a, b) => Number(suggested.includes(b.family)) - Number(suggested.includes(a.family)));

  async function generate() {
    setBusy(true);
    setError(null);
    try {
      const guide = await request<any>('POST', '/v1/guide', { target_model: model.trim(), target_arch: arch, catalog_entry_id: entryId });
      const persisted = await saveGuide(guide);
      setOpen({ guide, persisted });
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  if (open) {
    return (
      <Screen eyebrow="OFFLINE GUIDE" title="Recovery guide">
        <GuideView guide={open.guide} persisted={open.persisted} />
        <Button label="Back to guides" kind="secondary" onPress={() => setOpen(null)} />
      </Screen>
    );
  }

  return (
    <Screen eyebrow="TAKE IT TO THE BROKEN COMPUTER" title="Guides">
      {/* Errors (a failed deletion included) show whether or not the phone is paired. */}
      {guidesError ? <Notice text={`Guides saved earlier on this phone could not be loaded: ${guidesError}. They are left untouched; new guides are kept only until the app closes.`} /> : null}
      {error ? <Notice text={error} /> : null}
      {guides.length > 0 ? (
        <Card>
          <H>Saved on this phone</H>
          {guides.map((saved, index) => (
            <View key={`${saved.guide?.guide_sha256}-${index}`} style={{ gap: 4 }}>
              <Choice label={`${saved.guide?.os_name} · ${saved.guide?.target_model}`} detail={new Date(saved.saved_at_unix * 1000).toLocaleString()} onPress={() => setOpen({ guide: saved.guide, persisted: saved.persisted !== false })} />
              <Button label="Delete" kind="quiet" onPress={async () => {
                if (!(await deleteGuide(index))) setError('This guide could not be deleted from the phone. It is still saved; try again.');
                else setError(null);
              }} />
            </View>
          ))}
        </Card>
      ) : null}
      {!pairing ? (
        <P muted>Pair with ARCWYRE Drive to create a new guide. Saved guides work without a connection.</P>
      ) : (
        <Card>
          <H>New guide</H>
          <TextInput
            value={model}
            onChangeText={setModel}
            placeholder="Computer model, e.g. Dell Latitude 7490"
            placeholderTextColor={C.faint}
            maxLength={120}
            style={{ color: C.ink, borderColor: C.line, borderWidth: 1, borderRadius: R.sm, padding: 12, backgroundColor: C.bg }}
          />
          <View style={{ flexDirection: 'row', gap: 8 }}>
            {['x86_64', 'arm64'].map((a) => (
              <View key={a} style={{ flex: 1 }}>
                <Choice label={a === 'x86_64' ? 'Intel / AMD' : 'ARM / Apple silicon'} selected={arch === a} onPress={() => { setArch(a); setEntryId(null); }} />
              </View>
            ))}
          </View>
          {choices.map((e) => (
            <Choice key={e.id} label={`${e.name} ${e.version}`} detail={suggested.includes(e.family) ? 'Suggested by your diagnosis' : e.publisher} selected={entryId === e.id} onPress={() => setEntryId(e.id)} />
          ))}
          <Button label="Create and save guide" onPress={generate} busy={busy} disabled={!model.trim() || !entryId} />
        </Card>
      )}
    </Screen>
  );
}
