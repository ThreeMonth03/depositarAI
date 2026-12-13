import areaData from "./assets/map-areas.json" with { type: "json" };

export type Bounds = [west: number, south: number, east: number, north: number];

export const areas: Record<string, { name: string; neighbors: string[] }> =
  areaData.areas;
export const regions: Record<string, string[]> = areaData.regions;

export const MAX_BOX_DEGREES = 10;
const coord = "-?[0-9]{1,3}\\.[0-9]{7}";
const mapKey = new RegExp(
  `^(?:county:[0-9]{5}|bbox:${coord}(?:,${coord}){3})$`,
);

export function isMapArea(value: unknown): value is string {
  return typeof value === "string" && mapKey.test(value);
}

export function areaLabel(area?: string): string | undefined {
  const [kind, code] = area?.split(":") ?? [];
  if (kind === "bbox") return "地圖框選";
  if (kind === "region") return code;
  if (!areas[code]) return undefined;
  return kind === "near" ? `${areas[code].name}及鄰近地區` : areas[code].name;
}

export function boxIssue(bounds: Bounds) {
  const [w, s, e, n] = bounds.map((number) => Number(number.toFixed(7)));
  if (!(-180 <= w && w <= 180 && -180 <= e && e <= 180))
    return { fields: [0, 2], text: "西界經度和東界經度須介於 −180° 與 180°。" };
  if (!(-90 <= s && s <= 90 && -90 <= n && n <= 90))
    return { fields: [1, 3], text: "南界緯度和北界緯度須介於 −90° 與 90°。" };
  if (w >= e)
    return {
      fields: [0, 2],
      text: "西界經度須小於東界經度，範圍不可跨越換日線。",
    };
  if (s >= n) return { fields: [1, 3], text: "南界緯度須小於北界緯度。" };
  if (Math.round((e - w) * 1e7) > MAX_BOX_DEGREES * 1e7)
    return {
      fields: [0, 2],
      text: `西界經度到東界經度最多相差 ${MAX_BOX_DEGREES}°。`,
    };
  if (Math.round((n - s) * 1e7) > MAX_BOX_DEGREES * 1e7)
    return {
      fields: [1, 3],
      text: `南界緯度到北界緯度最多相差 ${MAX_BOX_DEGREES}°。`,
    };
}

export function boxKey(bounds: Bounds): string | undefined {
  if (boxIssue(bounds)) return undefined;
  return `bbox:${bounds.map((number) => number.toFixed(7)).join(",")}`;
}
