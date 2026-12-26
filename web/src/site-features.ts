import type { TracePolicy } from "./api/endpoints";

export type SiteFeatures = NonNullable<TracePolicy["features"]>;

const all: SiteFeatures = {
  ai_summary: true,
  catalog_file: true,
  public_entry: true,
  sharing: true,
};

/** What this site has of the parts that a site can do without. */
export const siteFeaturesOf = (policy?: TracePolicy | null) =>
  policy?.features ?? all;
