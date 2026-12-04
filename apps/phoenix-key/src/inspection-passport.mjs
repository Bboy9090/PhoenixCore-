// This is a serialization of native observations, not a readiness score.
export function inspectionPassport(receipt, observedAt) {
  const summary={header_observed:0,missing:0,other:0};
  for(const o of receipt.observations) {
    if(o.status==="header_observed") summary.header_observed++;
    else if(o.status==="missing") summary.missing++;
    else summary.other++;
  }
  return {
    schema:"phoenix-key.boot-inspection/v1",
    observed_at:observedAt,
    scope:"read-only header observations",
    signed:false,
    bootability_proven:false,
    repair_authorized:false,
    summary,
    inspection:receipt
  };
}
