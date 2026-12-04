type Observation={relative_path:string;status:string;bytes:number|null;detail:string};
type Inspection={kind:string;root:string;observations:Observation[];bootability_proven:boolean;executable:boolean};
export function inspectionPassport(receipt:Inspection,observedAt:string):{schema:string;observed_at:string;scope:string;signed:false;bootability_proven:false;repair_authorized:false;summary:{header_observed:number;missing:number;other:number};inspection:Inspection};
