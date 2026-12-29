import { useCallback, useEffect, useRef, useState } from 'react';
import { View } from 'react-native';
import { router } from 'expo-router';
import { Button, Card, H, Notice, P, Pill, Row, Screen } from '../../components/ui';
import { errorText, useLink } from '../../lib/link';

export interface MediaTarget {
  drive_path: string;
  display_name: string;
  size_human: string;
  is_eligible: boolean;
  bus_protocol?: string | null;
  confidence?: string;
  warnings?: string[];
  block_reasons?: string[];
}

interface Peripheral {
  vendor_name?: string | null;
  manufacturer?: string | null;
  product_name?: string | null;
  platform: string;
  transport: string;
  mode: string;
  recommended_workflow?: string;
}

function deviceLabel(device: Peripheral): string {
  return device.product_name || [device.manufacturer || device.vendor_name, device.platform].filter(Boolean).join(' ') || 'USB device';
}

export default function DrivesScreen() {
  const { pairing, request } = useLink();
  const [targets, setTargets] = useState<MediaTarget[] | null>(null);
  const [peripherals, setPeripherals] = useState<Peripheral[] | null>(null);
  const [peripheralError, setPeripheralError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // One computer's drives must never be shown as another's: drop the inventory
  // when the pairing changes and ignore answers that belong to an older session.
  const session = pairing?.sessionId ?? null;
  const sessionRef = useRef(session);
  useEffect(() => {
    sessionRef.current = session;
    setTargets(null);
    setPeripherals(null);
    setPeripheralError(null);
    setError(null);
  }, [session]);

  const scan = useCallback(async () => {
    if (!pairing) return;
    const asked = pairing.sessionId;
    const current = () => sessionRef.current === asked;
    setBusy(true);
    setError(null);
    setPeripheralError(null);
    try {
      const media = await request<{ devices: MediaTarget[] }>('GET', '/v1/media-targets');
      if (!current()) return;
      setTargets(media.devices ?? []);
      try {
        const found = await request<Peripheral[]>('GET', '/v1/peripherals');
        if (current()) setPeripherals(found);
      } catch (e) {
        // Storage results stay; a failed device scan is reported, never shown
        // as "no devices connected".
        if (current()) {
          setPeripherals(null);
          setPeripheralError(errorText(e));
        }
      }
    } catch (e) {
      if (current()) {
        setTargets(null);
        setPeripherals(null);
        setError(errorText(e));
      }
    } finally {
      if (current()) setBusy(false);
    }
  }, [pairing, request]);

  useEffect(() => { scan(); }, [scan]);

  if (!pairing) {
    return (
      <Screen eyebrow="DESKTOP SCAN" title="Drives">
        <P muted>Pair with ARCWYRE Drive on your computer to see the USB drives plugged into it.</P>
        <Button label="Pair with desktop" onPress={() => router.push('/pair')} />
      </Screen>
    );
  }

  return (
    <Screen eyebrow="DESKTOP SCAN" title="Drives">
      <P muted>What the computer sees right now. The desktop scans again before any write, so this list is for planning.</P>
      {error ? <Notice text={error} /> : null}
      <Button label={targets ? 'Scan again' : 'Scan'} kind="secondary" onPress={scan} busy={busy} />
      {targets && targets.length === 0 ? <Card><P>No storage targets found. Plug a USB drive into the computer and scan again.</P></Card> : null}
      {targets?.map((target) => (
        <Card key={target.drive_path} tone={target.is_eligible ? 'blue' : 'plain'}>
          <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
            <H>{target.display_name}</H>
            <Pill label={target.is_eligible ? 'CAN BE USED' : 'BLOCKED'} tone={target.is_eligible ? 'good' : 'danger'} />
          </View>
          <Row label="Path" value={target.drive_path} />
          <Row label="Size" value={target.size_human} />
          {target.bus_protocol ? <Row label="Connection" value={target.bus_protocol} /> : null}
          {(target.block_reasons ?? []).map((reason) => <P key={reason} small muted>Blocked: {reason}</P>)}
          {(target.warnings ?? []).map((warning) => <P key={warning} small muted>Note: {warning}</P>)}
          {target.is_eligible ? (
            <Button label="Plan media for this drive" kind="secondary" onPress={() => router.push({ pathname: '/create', params: { drive: target.drive_path } })} />
          ) : null}
        </Card>
      ))}
      {peripheralError ? (
        <Card>
          <H>Connected service devices</H>
          <Notice text={`The computer could not check for phones, tablets or Macs in recovery modes, so none are listed: ${peripheralError}`} />
        </Card>
      ) : null}
      {peripherals && peripherals.length > 0 ? (
        <Card>
          <H>Connected service devices</H>
          <P muted small>Phones, tablets and Macs in recovery, DFU, fastboot or similar modes.</P>
          {peripherals.map((device, index) => (
            <View key={`${deviceLabel(device)}-${index}`} style={{ paddingVertical: 6 }}>
              <Row label={deviceLabel(device)} value={`${device.mode} · ${device.transport}`} />
              {device.recommended_workflow ? <P small muted>{device.recommended_workflow}</P> : null}
            </View>
          ))}
        </Card>
      ) : null}
    </Screen>
  );
}
