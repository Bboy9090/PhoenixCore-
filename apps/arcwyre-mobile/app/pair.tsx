import { useRef, useState } from 'react';
import { StyleSheet, Text, TextInput, View } from 'react-native';
import { CameraView, useCameraPermissions } from 'expo-camera';
import * as Clipboard from 'expo-clipboard';
import { router } from 'expo-router';
import { Button, Card, H, Notice, P, Screen } from '../components/ui';
import { errorText, useLink } from '../lib/link';
import { PAIRING_CODE_PREFIX } from '../lib/protocol';
import { C, R } from '../lib/theme';

export default function PairScreen() {
  const { pair } = useLink();
  const [permission, requestPermission] = useCameraPermissions();
  const [scanning, setScanning] = useState(false);
  const [code, setCode] = useState('');
  const [error, setError] = useState<string | null>(null);
  const handled = useRef(false);

  async function accept(raw: string) {
    try {
      await pair(raw);
      router.back();
    } catch (e) {
      handled.current = false;
      setError(errorText(e));
    }
  }

  return (
    <Screen eyebrow="STEP 1 OF 2" title="Pair with ARCWYRE Drive">
      <P muted>On your computer, open ARCWYRE Drive → Phone Link → Start Phone Link. Both devices must be on the same Wi-Fi.</P>
      {error ? <Notice text={error} /> : null}
      <Card tone="blue">
        <H>Scan the QR code</H>
        {scanning && permission?.granted ? (
          <View style={styles.cameraFrame}>
            <CameraView
              style={StyleSheet.absoluteFill}
              facing="back"
              barcodeScannerSettings={{ barcodeTypes: ['qr'] }}
              onBarcodeScanned={({ data }) => {
                if (handled.current || !data.startsWith(PAIRING_CODE_PREFIX)) return;
                handled.current = true;
                setScanning(false);
                accept(data);
              }}
            />
          </View>
        ) : (
          <Button
            label={permission?.granted ? 'Open camera' : 'Allow camera and scan'}
            onPress={async () => {
              setError(null);
              const granted = permission?.granted || (await requestPermission()).granted;
              if (granted) setScanning(true);
              else setError('Camera access was not allowed. Paste the pairing code instead.');
            }}
          />
        )}
      </Card>
      <Card>
        <H>Or paste the pairing code</H>
        <P muted small>On the desktop choose “No camera? Show pairing code”, copy it, and paste it here.</P>
        <TextInput
          value={code}
          onChangeText={setCode}
          placeholder="ARCWYRE1:…"
          placeholderTextColor={C.faint}
          autoCapitalize="none"
          autoCorrect={false}
          multiline
          style={styles.input}
        />
        <Button label="Paste from clipboard" kind="secondary" onPress={async () => setCode((await Clipboard.getStringAsync()).trim())} />
        <Button label="Pair" onPress={() => accept(code)} disabled={!code.trim()} />
      </Card>
      <Text style={styles.footnote}>The code contains a one-time key for this pairing only. It stops working when the desktop link closes.</Text>
    </Screen>
  );
}

const styles = StyleSheet.create({
  cameraFrame: { height: 280, borderRadius: R.md, overflow: 'hidden', borderWidth: 1, borderColor: C.blue },
  input: { minHeight: 80, color: C.ink, backgroundColor: C.bg, borderColor: C.line, borderWidth: 1, borderRadius: R.sm, padding: 12, fontFamily: 'Courier', fontSize: 12 },
  footnote: { color: C.faint, fontSize: 12, lineHeight: 18 },
});
