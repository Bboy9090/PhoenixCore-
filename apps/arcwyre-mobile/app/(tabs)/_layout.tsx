import { Tabs } from 'expo-router';
import { Ionicons } from '@expo/vector-icons';
import type { ColorValue } from 'react-native';
import { C } from '../../lib/theme';

type IconName = keyof typeof Ionicons.glyphMap;
const tab = (title: string, icon: IconName) => ({
  title,
  tabBarIcon: ({ color, size }: { color: ColorValue; size: number }) => <Ionicons name={icon} size={size} color={color as string} />,
});

export default function TabLayout() {
  return (
    <Tabs
      screenOptions={{
        headerShown: false,
        tabBarActiveTintColor: C.blue,
        tabBarInactiveTintColor: C.faint,
        tabBarStyle: { backgroundColor: C.panel, borderTopColor: C.line },
        tabBarLabelStyle: { fontSize: 11, fontWeight: '600' },
      }}
    >
      <Tabs.Screen name="index" options={tab('Link', 'link')} />
      <Tabs.Screen name="diagnose" options={tab('Diagnose', 'pulse')} />
      <Tabs.Screen name="drives" options={tab('Drives', 'hardware-chip')} />
      <Tabs.Screen name="create" options={tab('Create', 'flash')} />
      <Tabs.Screen name="guide" options={tab('Guide', 'book')} />
    </Tabs>
  );
}
