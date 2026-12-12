export type Bounds = [west: number, south: number, east: number, north: number];

export const MAX_BOX_DEGREES = 10;
const coord = "-?[0-9]{1,3}\\.[0-9]{7}";
const mapKey = new RegExp(
  `^(?:county:[0-9]{5}|bbox:${coord}(?:,${coord}){3})$`,
);

export function isMapArea(value: unknown): value is string {
  return typeof value === "string" && mapKey.test(value);
}

export function boxKey([west, south, east, north]: Bounds): string | undefined {
  const values = [west, south, east, north].map((number) => number.toFixed(7));
  const [w, s, e, n] = values.map(Number);
  if (
    !(-180 <= w && w < e && e <= 180 && -90 <= s && s < n && n <= 90) ||
    Math.round((e - w) * 1e7) > MAX_BOX_DEGREES * 1e7 ||
    Math.round((n - s) * 1e7) > MAX_BOX_DEGREES * 1e7
  )
    return undefined;
  return `bbox:${values.join(",")}`;
}
