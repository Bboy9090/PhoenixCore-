import type { ReactNode } from 'react';
import { ActivityIndicator, Pressable, ScrollView, StyleSheet, Text, View, type ViewStyle } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { C, R, S } from '../lib/theme';

export function Screen({ title, eyebrow, children, refresh }: { title: string; eyebrow?: string; children: ReactNode; refresh?: ReactNode }) {
  return (
    <SafeAreaView style={styles.safe} edges={['top']}>
      <ScrollView contentContainerStyle={styles.scroll} keyboardShouldPersistTaps="handled">
        <View style={styles.header}>
          <View style={{ flex: 1 }}>
            {eyebrow ? <Text style={styles.eyebrow}>{eyebrow}</Text> : null}
            <Text style={styles.title}>{title}</Text>
          </View>
          {refresh}
        </View>
        {children}
      </ScrollView>
    </SafeAreaView>
  );
}

export function Card({ children, tone = 'plain', style }: { children: ReactNode; tone?: 'plain' | 'blue' | 'copper' | 'danger'; style?: ViewStyle }) {
  const toneStyle = tone === 'blue' ? styles.cardBlue : tone === 'copper' ? styles.cardCopper : tone === 'danger' ? styles.cardDanger : null;
  return <View style={[styles.card, toneStyle, style]}>{children}</View>;
}

export function H({ children }: { children: ReactNode }) {
  return <Text style={styles.h}>{children}</Text>;
}

export function P({ children, muted, small }: { children: ReactNode; muted?: boolean; small?: boolean }) {
  return <Text style={[styles.p, muted && { color: C.muted }, small && { fontSize: 12 }]}>{children}</Text>;
}

export function Button({ label, onPress, kind = 'primary', disabled, busy }: { label: string; onPress: () => void; kind?: 'primary' | 'secondary' | 'quiet'; disabled?: boolean; busy?: boolean }) {
  const style = kind === 'primary' ? styles.btnPrimary : kind === 'secondary' ? styles.btnSecondary : styles.btnQuiet;
  const textStyle = kind === 'primary' ? styles.btnPrimaryText : styles.btnSecondaryText;
  return (
    <Pressable accessibilityRole="button" onPress={onPress} disabled={disabled || busy} style={({ pressed }) => [styles.btn, style, (disabled || busy) && { opacity: 0.45 }, pressed && { opacity: 0.8 }]}>
      {busy ? <ActivityIndicator color={kind === 'primary' ? C.bg : C.blue} /> : <Text style={textStyle}>{label}</Text>}
    </Pressable>
  );
}

export function Pill({ label, tone = 'blue' }: { label: string; tone?: 'blue' | 'copper' | 'good' | 'danger' | 'muted' }) {
  const color = { blue: C.blue, copper: C.copper, good: C.good, danger: C.danger, muted: C.muted }[tone];
  return <Text style={[styles.pill, { color, borderColor: color }]}>{label}</Text>;
}

export function Row({ label, value }: { label: string; value: string }) {
  return (
    <View style={styles.row}>
      <Text style={styles.rowLabel}>{label}</Text>
      <Text style={styles.rowValue}>{value}</Text>
    </View>
  );
}

export function Notice({ text, tone = 'danger' }: { text: string; tone?: 'danger' | 'copper' }) {
  return <Card tone={tone}><Text style={{ color: tone === 'danger' ? C.danger : C.copper, fontSize: 14, lineHeight: 20 }}>{text}</Text></Card>;
}

export function Choice({ label, detail, selected, onPress }: { label: string; detail?: string; selected?: boolean; onPress: () => void }) {
  return (
    <Pressable accessibilityRole="button" accessibilityState={{ selected }} onPress={onPress} style={[styles.choice, selected && styles.choiceSelected]}>
      <Text style={[styles.choiceLabel, selected && { color: C.blue }]}>{label}</Text>
      {detail ? <Text style={styles.choiceDetail}>{detail}</Text> : null}
    </Pressable>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: C.bg },
  scroll: { padding: S.lg, paddingBottom: 48, gap: S.md },
  header: { flexDirection: 'row', alignItems: 'flex-end', marginBottom: S.sm, marginTop: S.sm },
  eyebrow: { color: C.copper, fontSize: 11, fontWeight: '700', letterSpacing: 2, marginBottom: 4 },
  title: { color: C.ink, fontSize: 28, fontWeight: '700' },
  card: { backgroundColor: C.panel, borderRadius: R.md, borderWidth: 1, borderColor: C.line, padding: S.lg, gap: S.sm },
  cardBlue: { borderColor: C.blueDeep, backgroundColor: '#0c1822' },
  cardCopper: { borderColor: C.copperDeep, backgroundColor: '#1a130b' },
  cardDanger: { borderColor: '#6d343c', backgroundColor: C.dangerDeep },
  h: { color: C.ink, fontSize: 17, fontWeight: '700' },
  p: { color: C.ink, fontSize: 14, lineHeight: 20 },
  btn: { borderRadius: R.sm, paddingVertical: 14, paddingHorizontal: S.lg, alignItems: 'center', marginTop: S.xs },
  btnPrimary: { backgroundColor: C.blue },
  btnSecondary: { borderWidth: 1, borderColor: C.blue, backgroundColor: 'transparent' },
  btnQuiet: { backgroundColor: C.raised },
  btnPrimaryText: { color: C.bg, fontWeight: '700', fontSize: 15 },
  btnSecondaryText: { color: C.blue, fontWeight: '600', fontSize: 15 },
  pill: { borderWidth: 1, borderRadius: 999, paddingHorizontal: 10, paddingVertical: 3, fontSize: 11, fontWeight: '700', overflow: 'hidden', alignSelf: 'flex-start' },
  row: { flexDirection: 'row', justifyContent: 'space-between', gap: S.md, paddingVertical: 4 },
  rowLabel: { color: C.muted, fontSize: 13 },
  rowValue: { color: C.ink, fontSize: 13, flexShrink: 1, textAlign: 'right' },
  choice: { borderWidth: 1, borderColor: C.line, borderRadius: R.sm, padding: S.md, backgroundColor: C.raised, gap: 2 },
  choiceSelected: { borderColor: C.blue, backgroundColor: '#0c1822' },
  choiceLabel: { color: C.ink, fontSize: 15, fontWeight: '600' },
  choiceDetail: { color: C.muted, fontSize: 12 },
});
