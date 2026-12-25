import type { TracePolicy } from "./api/endpoints";

export type Features = NonNullable<TracePolicy["features"]>;

const all: Features = {
  ai_summary: true,
  catalog_file: true,
  public_entry: true,
  sharing: true,
};

/** What this site has of the parts that a site can do without. */
export const featuresOf = (policy?: TracePolicy | null) =>
  policy?.features ?? all;
