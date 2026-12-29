// Feature gates driven by the native command manifest (migrated from Bobby's
// Workshop src/lib/featureGates.ts). The desktop backend reports the commands
// this build actually registers (`registered_commands`); the UI shows a feature
// only when its command is there, instead of guessing from the edition name.
import { useCallback, useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/tauri";

export type RegisteredCommandManifest = readonly string[] | null;
export type CapabilityState = "loading" | "available" | "unavailable" | "failed" | "browser";

export function hasRegisteredCommand(manifest: RegisteredCommandManifest, command: string): boolean {
  return manifest?.includes(command) === true;
}

export function capabilityState(
  manifest: RegisteredCommandManifest,
  command: string,
  options: { failed?: boolean; desktop?: boolean } = {},
): CapabilityState {
  if (options.desktop === false) return "browser";
  if (options.failed) return "failed";
  if (manifest === null) return "loading";
  return hasRegisteredCommand(manifest, command) ? "available" : "unavailable";
}

export interface CommandManifest {
  commands: RegisteredCommandManifest;
  failed: boolean;
  desktop: boolean;
  has: (command: string) => boolean;
  state: (command: string) => CapabilityState;
  retry: () => void;
}

const isDesktop = () => typeof window !== "undefined" && "__TAURI__" in window;

let cached: string[] | null = null;
let inflight: Promise<string[]> | null = null;

function loadManifest(): Promise<string[]> {
  if (cached) return Promise.resolve(cached);
  if (!inflight) {
    inflight = invoke<string[]>("registered_commands")
      .then((commands) => {
        if (!Array.isArray(commands) || !commands.every((c) => typeof c === "string")) {
          throw new Error("the backend returned an unreadable command manifest");
        }
        cached = commands;
        return commands;
      })
      .finally(() => {
        inflight = null;
      });
  }
  return inflight;
}

export function useCommandManifest(): CommandManifest {
  const desktop = isDesktop();
  const [commands, setCommands] = useState<RegisteredCommandManifest>(cached);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!desktop) return;
    let live = true;
    setFailed(false);
    loadManifest()
      .then((list) => live && setCommands(list))
      .catch(() => live && setFailed(true));
    return () => {
      live = false;
    };
  }, [desktop, attempt]);

  const has = useCallback((command: string) => desktop && !failed && hasRegisteredCommand(commands, command), [desktop, failed, commands]);
  const state = useCallback((command: string) => capabilityState(commands, command, { failed, desktop }), [commands, failed, desktop]);
  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  return { commands, failed, desktop, has, state, retry };
}
