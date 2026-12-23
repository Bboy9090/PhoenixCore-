import { useState } from 'react';
import { Text, View } from 'react-native';
import { router } from 'expo-router';
import { Button, Card, Choice, H, P, Pill, Screen } from '../../components/ui';
import { SYMPTOMS, assess } from '../../lib/diagnosis';
import { C } from '../../lib/theme';

export default function DiagnoseScreen() {
  const [symptom, setSymptom] = useState<string | null>(null);
  const result = symptom ? assess(symptom) : null;

  return (
    <Screen eyebrow="WORKS OFFLINE" title="What is the computer doing?">
      {!result ? (
        <>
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
