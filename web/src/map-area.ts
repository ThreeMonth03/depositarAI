import limits from "./generated/limits";
import areaData from "./generated/map-areas.json" with { type: "json" };
import type { Messages } from "./locale-zh-tw";
import { regionLabel } from "./search/notices";

export const coordinates = ["west", "south", "east", "north"] as const;

export function boxCoordinates(area: string, messages: Messages) {
  return area
    .slice(5)
    .split(",")
    .map((value, index) => {
      const label = messages.mapCoordinates[coordinates[index]];
      return `${label} ${String(Number(value))}`;
    })
    .join(" · ");
}

export type Bounds = [west: number, south: number, east: number, north: number];

export const areas: Record<string, { name: string; neighbors: string[] }> =
  areaData.areas;
export const regions: Record<string, string[]> = areaData.regions;

export const MAX_BOX_DEGREES = limits.mapBoxDegrees;
const MAX_RADIUS_KM = 50;
const coord = "-?[0-9]{1,3}\\.[0-9]{7}";
const mapKey = new RegExp(
  `^(?:county:([0-9]{5}(?:[0-9]{3})?)|bbox:${coord}(?:,${coord}){3})$`,
);

export function isMapArea(value: unknown): value is string {
  if (typeof value !== "string") return false;
  const match = mapKey.exec(value);
  return match !== null && (!match[1] || Object.hasOwn(areas, match[1]));
}

export function isAreaPreference(value: unknown): boolean {
  return typeof value === "string" && value.startsWith("prefer:");
}

function adminLabel(code: string, messages: Messages): string {
  // Several counties have a district with the same name.
  if (code.length === 8)
    return messages.township(
      areas[code].name,
      adminLabel(code.slice(0, 5), messages),
    );
  if (Object.hasOwn(messages.counties, code)) {
    return messages.counties[code as keyof Messages["counties"]];
  }
  return areas[code].name;
}

export function areaLabel(
  area: string | undefined,
  messages: Messages,
): string | undefined {
  const [kind, code] = area?.split(":") ?? [];
  if (kind === "bbox") return messages.mapBox;
  if (kind === "radius") {
    const [longitude, latitude, distance] = code.split(",").map(Number);
    const label = messages.radiusLabel(longitude, latitude, distance);
    return distance === MAX_RADIUS_KM ? messages.searchLimit(label) : label;
  }
  if (kind === "region") return regionLabel(code, messages) ?? code;
  if (!areas[code]) return undefined;
  const name = adminLabel(code, messages);
  return kind === "near" ? messages.mapNearby(name) : name;
}

export function boxIssue(bounds: Bounds) {
  const [w, s, e, n] = bounds.map((number) => Number(number.toFixed(7)));
  if (!(-180 <= w && w <= 180 && -180 <= e && e <= 180))
    return {
      fields: [0, 2],
      text: (messages: Messages) => messages.mapBoxLongitudeRange,
    };
  if (!(-90 <= s && s <= 90 && -90 <= n && n <= 90))
    return {
      fields: [1, 3],
      text: (messages: Messages) => messages.mapBoxLatitudeRange,
    };
  if (w >= e)
    return {
      fields: [0, 2],
      text: (messages: Messages) => messages.mapBoxLongitudeOrder,
    };
  if (s >= n)
    return {
      fields: [1, 3],
      text: (messages: Messages) => messages.mapBoxLatitudeOrder,
    };
  if (Math.round((e - w) * 1e7) > MAX_BOX_DEGREES * 1e7)
    return {
      fields: [0, 2],
      text: (messages: Messages) =>
        messages.mapBoxLongitudeSpan(MAX_BOX_DEGREES),
    };
  if (Math.round((n - s) * 1e7) > MAX_BOX_DEGREES * 1e7)
    return {
      fields: [1, 3],
      text: (messages: Messages) =>
        messages.mapBoxLatitudeSpan(MAX_BOX_DEGREES),
    };
  return undefined;
}

export function boxKey(bounds: Bounds): string | undefined {
  if (boxIssue(bounds)) return undefined;
  return `bbox:${bounds.map((number) => number.toFixed(7)).join(",")}`;
}
