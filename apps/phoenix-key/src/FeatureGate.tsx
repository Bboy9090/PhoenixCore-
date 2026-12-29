import type { ReactNode } from "react";
import type { CommandManifest } from "./featureGates";

export interface FeatureGateProps {
  manifest: CommandManifest;
  requiredCommand: string;
  feature: string;
  children: ReactNode;
  unavailableMessage?: string;
}

// Shows `children` only when this build registers `requiredCommand`.
// Otherwise it says plainly why the feature is not here; it never fakes it.
export default function FeatureGate({ manifest, requiredCommand, feature, children, unavailableMessage }: FeatureGateProps) {
  const state = manifest.state(requiredCommand);
  if (state === "available") return <>{children}</>;
  const copy = {
    loading: { title: `Checking ${feature}`, body: "Asking the desktop engine which features this build includes." },
    failed: { title: `${feature} is locked`, body: "The desktop engine did not report its feature list, so this stays locked rather than guessing." },
    browser: { title: `${feature} needs the desktop app`, body: "This preview runs in a browser. Open ARCWYRE Drive on your computer to use it." },
    unavailable: { title: `${feature} is not in this edition`, body: unavailableMessage ?? "This build does not include it. Other features keep working." },
  }[state];
  return <section className="details panel" role="status" aria-label={copy.title}>
    <div className="detail-body">
      <div className="warning-box">
        <strong>{copy.title}</strong>
        <p>{copy.body}</p>
        {state === "failed" && <button className="suite-secondary" onClick={manifest.retry}>Retry</button>}
      </div>
    </div>
  </section>;
}
