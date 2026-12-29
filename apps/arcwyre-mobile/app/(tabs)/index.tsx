import { useCallback, useEffect, useRef, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';
import { router } from 'expo-router';
import { Button, Card, H, Notice, P, Pill, Row, Screen } from '../../components/ui';
import { errorText, useLink } from '../../lib/link';
import { C } from '../../lib/theme';

interface DesktopStatus {
  product: string;
  version: string;
  host_os: string;
  host_arch: string;
  hardware_scan: boolean;
  physical_media_write_on_desktop: boolean;
  pairing_expires_at_unix: number;
}

export default function LinkScreen() {
  const { pairing, verification, loaded, request, forget } = useLink();
  const [status, setStatus] = useState<DesktopStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [now, setNow] = useState(Math.floor(Date.now() / 1000));

  // A status answer belongs to the pairing it was asked through. When the
  // pairing changes, drop it and ignore answers still on their way.
  const sessionId = pairing?.sessionId ?? null;
  const sessionRef = useRef(sessionId);
  useEffect(() => {
    sessionRef.current = sessionId;
    setStatus(null);
    setError(null);
    setBusy(false);
  }, [sessionId]);

  const refresh = useCallback(async () => {
    if (!pairing) return;
    const asked = pairing.sessionId;
    setBusy(true);
    setError(null);
    try {
      const result = await request<DesktopStatus>('GET', '/v1/status');
      if (sessionRef.current === asked) setStatus(result);
    } catch (e) {
      if (sessionRef.current === asked) {
        setStatus(null);
        setError(errorText(e));
      }
    } finally {
      if (sessionRef.current === asked) setBusy(false);
    }
  }, [pairing, request]);

  useEffect(() => { refresh(); }, [refresh]);
  useEffect(() => {
    const timer = setInterval(() => setNow(Math.floor(Date.now() / 1000)), 1000);
    return () => clearInterval(timer);
  }, []);

  const left = pairing ? Math.max(0, pairing.expiresAtUnix - now) : 0;
  // The desktop closes the link at expiry; an earlier answer is not current
  // connectivity after that.
  const expired = !!pairing && left === 0;
  const live = !!status && !expired;

  return (
    <Screen eyebrow="ARCWYRE DRIVE MOBILE" title="Phone link">
      {!loaded ? null : !pairing ? (
        <>
          <Card tone="copper">
            <H>Diagnose here. Build on your computer.</H>
            <P>Pair with ARCWYRE Drive on a computer to see its USB drives, check OS images, get offline recovery guides and send a build plan to the desktop.</P>
            <P muted small>Drives are only ever erased or written on the computer, after it re-checks the drive and you type the authorization phrase there.</P>
          </Card>
          <Button label="Pair with desktop" onPress={() => router.push('/pair')} />
          <Card>
            <H>No computer nearby?</H>
            <P muted>Diagnose and Guide work without a connection. Guides you saved earlier stay on this phone.</P>
          </Card>
        </>
      ) : (
        <>
          <Card tone="blue">
            <View style={styles.headerRow}>
              <H>{expired ? 'Link expired' : live ? 'Connected' : busy ? 'Connecting…' : 'Not reachable'}</H>
              <Pill label={expired ? 'EXPIRED' : live ? 'LIVE' : 'OFFLINE'} tone={live ? 'good' : 'muted'} />
            </View>
            <Text style={styles.verifyLabel}>Verification number. It must match the desktop screen:</Text>
            <Text style={styles.verify}>{verification?.slice(0, 3)} {verification?.slice(3)}</Text>
            <Row label="Link closes in" value={`${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`} />
            <Row label="Desktop address" value={pairing.hosts.map((h) => `${h}:${pairing.port}`).join(', ')} />
            {live && status ? (
              <>
                <Row label="Desktop" value={[status.product, status.version].filter(Boolean).join(' ')} />
                <Row label="Computer" value={[status.host_os, status.host_arch].filter(Boolean).join(' · ')} />
                <Row label="Writes media" value={status.physical_media_write_on_desktop ? 'Yes, on the desktop only' : 'Not on this computer'} />
              </>
            ) : null}
          </Card>
          {error ? <Notice text={error} /> : null}
          {expired ? <Notice text="This link has closed. Start Phone Link on the computer again and pair this phone with the new code." /> : null}
          {expired ? <Button label="Pair again" onPress={async () => { await forget(); setStatus(null); router.push('/pair'); }} /> : <Button label="Refresh" kind="secondary" onPress={refresh} busy={busy} />}
          <Button label="Unpair this phone" kind="quiet" onPress={async () => { await forget(); setStatus(null); }} />
          <P muted small>If the verification number does not match, unpair now: another device may be pretending to be your computer.</P>
        </>
      )}
    </Screen>
  );
}

const styles = StyleSheet.create({
  headerRow: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' },
  verifyLabel: { color: C.muted, fontSize: 12, marginTop: 4 },
  verify: { color: C.copper, fontSize: 34, fontWeight: '700', letterSpacing: 6, fontVariant: ['tabular-nums'] },
});
