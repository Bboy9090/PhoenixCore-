import { Stack } from 'expo-router';
import { StatusBar } from 'expo-status-bar';
import { SafeAreaProvider } from 'react-native-safe-area-context';
import { LinkProvider } from '../lib/link';
import { C } from '../lib/theme';

export default function RootLayout() {
  return (
    <SafeAreaProvider>
      <LinkProvider>
        <StatusBar style="light" />
        <Stack screenOptions={{ headerShown: false, contentStyle: { backgroundColor: C.bg } }}>
          <Stack.Screen name="(tabs)" />
          <Stack.Screen
            name="pair"
            options={{ presentation: 'modal', headerShown: true, title: 'Pair with desktop', headerStyle: { backgroundColor: C.panel }, headerTintColor: C.blue }}
          />
        </Stack>
      </LinkProvider>
    </SafeAreaProvider>
  );
}
