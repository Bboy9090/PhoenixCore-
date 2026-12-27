import { useEffect, useRef, useState } from 'react';
import { errorText, useLink } from '../../lib/link';
import { Text, View } from 'react-native';
import { router } from 'expo-router';
import { Button, Card, Choice, H, P, Pill, Screen } from '../../components/ui';
import { SYMPTOMS, assess } from '../../lib/diagnosis';
import { C } from '../../lib/theme';

interface DesktopDisk { device: string; model: string | null; verdict: string; verdict_reasons: string[]; smart_error?: string | null }
interface DesktopReport { host: { manufacturer?: string | null; model?: string | null; os?: string | null }; disks: DesktopDisk[]; drive_scan_error?: string | null; tools_missing: string[] }

function DesktopHealth() {
  const { pairing, request } = useLink();
  const [report, setReport] = useState<DesktopReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // A report belongs to the pairing it was collected through. When the
  // pairing changes, drop it and ignore any answer still on its way.
  const sessionId = pairing?.sessionId ?? null;
  const sessionRef = useRef(sessionId);
  useEffect(() => {
    sessionRef.current = sessionId;
    setReport(null);
    setError(null);
    setBusy(false);
  }, [sessionId]);
  if (!pairing) return null;
  return (
    <Card tone="blue">
      <H>The paired computer</H>
      <P muted small>Hardware and drive health reported by ARCWYRE Drive on your computer. Drive health needs administrator rights on the desktop for full detail.</P>
      {report ? (
        <>
          <P>{[report.host.manufacturer, report.host.model].filter(Boolean).join(' ') || 'Computer'}{report.host.os ? ` · ${report.host.os}` : ''}</P>
          {report.drive_scan_error ? (
            <>
              <Pill label="DRIVE SCAN FAILED" tone="danger" />
              <P muted small>The computer could not list its drives ({report.drive_scan_error}), so drive health was not checked.</P>
            </>
          ) : null}
          {report.disks.map((d) => (
            <View key={d.device} style={{ gap: 2 }}>
              <Pill label={d.verdict.toUpperCase()} tone={d.verdict === 'healthy' ? 'good' : d.verdict === 'unknown' ? 'muted' : 'danger'} />
              <P>{d.model ?? d.device}</P>
              {d.verdict_reasons.slice(0, 2).map((r) => <P key={r} muted small>{r}</P>)}
            </View>
          ))}
        </>
      ) : null}
      {error ? <P muted small>{error}</P> : null}
      <Button label={report ? 'Check again' : 'Check the computer'} kind="secondary" busy={busy} onPress={async () => {
        const asked = sessionRef.current;
        setBusy(true);
        setError(null);
        try {
          // Collection runs on the desktop and can take minutes with slow drives.
          const result = await request<DesktopReport>('GET', '/v1/diagnostics', undefined, { timeoutMs: 180_000 });
          if (sessionRef.current === asked) setReport(result);
        } catch (e) {
          if (sessionRef.current === asked) setError(errorText(e));
        } finally {
          if (sessionRef.current === asked) setBusy(false);
        }
      }} />
    </Card>
  );
}

export default function DiagnoseScreen() {
  const [symptom, setSymptom] = useState<string | null>(null);
  const result = symptom ? assess(symptom) : null;

  return (
    <Screen eyebrow="WORKS OFFLINE" title="What is the computer doing?">
      {!result ? (
        <>
          <DesktopHealth />
          <P muted>Pick what you see on the computer that needs help. This is general first-look guidance; it does not inspect the computer.</P>
          {SYMPTOMS.map((item) => (
            <Choice key={item.id} label={item.label} detail={item.detail} onPress={() => setSymptom(item.id)} />
          ))}
        </>
      ) : (
        <>
          <Card tone={result.protectDataFirst ? 'copper' : 'blue'}>
            {result.protectDataFirst ? <Pill label="PROTECT YOUR FILES FIRST" tone="copper" /> : null}
            <H>{result.headline}</H>
          </Card>
          <Card>
            <H>Next steps</H>
            {result.steps.map((step, index) => (
              <View key={step} style={{ flexDirection: 'row', gap: 10 }}>
                <Text style={{ color: C.blue, fontWeight: '700', width: 18 }}>{index + 1}</Text>
                <Text style={{ color: C.ink, flex: 1, lineHeight: 20 }}>{step}</Text>
              </View>
            ))}
          </Card>
          {result.desktopTools.length > 0 ? (
            <Card>
              <H>On the computer running ARCWYRE Drive</H>
              {result.desktopTools.map((tool) => <P key={tool} muted>• {tool}</P>)}
            </Card>
          ) : null}
          {result.mediaHelps ? (
            <>
              <Button label="Plan recovery media" onPress={() => router.push({ pathname: '/create', params: { families: result.suggestedFamilies.join(',') } })} />
              <Button label="Get an offline guide" kind="secondary" onPress={() => router.push({ pathname: '/guide', params: { families: result.suggestedFamilies.join(',') } })} />
            </>
          ) : null}
          <Button label="Choose a different symptom" kind="quiet" onPress={() => setSymptom(null)} />
        </>
      )}
    </Screen>
  );
}
