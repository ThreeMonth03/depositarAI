import type { map as chinese } from "../locale-zh-tw/map";

export const map: typeof chinese = {
  mapResultCounts: (box, visible, unknown, town) => {
    const area = box ? "the drawn area" : "the selected city or county";
    return `${String(visible)} in ${town ?? area} · ${String(unknown)} not clear`;
  },
  mapZoomIn: "Zoom in",
  mapZoomOut: "Zoom out",
  mapRegion: "Search area map",
  mapWorld: "World",
  mapTaiwan: "Taiwan",
  mapLeafletLicense: "Download Leaflet license",
  mapAttribution:
    " · Natural\u00a0Earth\u00a0· National Land Surveying and Mapping Center",
  mapCoordinateLegend: "Enter area coordinates (decimal degrees)",
  mapCoordinates: {
    west: "West longitude",
    south: "South latitude",
    east: "East longitude",
    north: "North latitude",
  },
  applyCoordinates: "Preview coordinates",
  choosePlace: (place) => `Choose ${place} and search again`,
  pickPlace: (name) => `Which place do you mean by “${name}”?`,
  chooseCounty: "Choose a city or county",
  chooseOption: "Select one",
  mapSelected: (area) => `Area selected: ${area}.`,
  mapInvalidArea: (max) =>
    `Each side must be ${String(max)}° or less. The area can’t cross the antimeridian.`,
  mapVisibleTooLarge: (max) =>
    `The map shows too large an area. Each side must be ${String(max)}° or less. Zoom in and try again.`,
  mapCancelDraw: "Cancel drawing",
  mapDraw: "Draw area",
  useVisibleArea: "Use visible area",
  mapUnavailable:
    "The map couldn’t load. You can still choose a county or enter coordinates.",
  mapDrawHint: "Drag from one corner to the opposite corner on the map.",
  areaFilter: "Place",
  mapLoading: "Loading map…",
  selectMapAreaClear: "Clear area",
  withoutArea: "Search without this area",
  restoreArea: "Restore area",
  mapBox: "Map selection",
  boxChange: (label, bounds) => `${label} (${bounds})`,
  mapBoxLongitudeRange:
    "West and east longitudes must be between −180° and 180°.",
  mapBoxLatitudeRange:
    "South and north latitudes must be between −90° and 90°.",
  mapBoxLongitudeOrder:
    "West longitude must be less than east longitude. The box must stay on one side of the antimeridian.",
  mapBoxLatitudeOrder: "South latitude must be less than north latitude.",
  mapBoxLongitudeSpan: (degrees) =>
    `West and east longitudes can differ by up to ${String(degrees)}°.`,
  mapBoxLatitudeSpan: (degrees) =>
    `South and north latitudes can differ by up to ${String(degrees)}°.`,
  township: (name, county) => `${name}, ${county}`,
  mapNearby: (name) => `${name} and nearby areas`,
  regionNorth: "Northern Taiwan",
  regionCentral: "Central Taiwan",
  regionSouth: "Southern Taiwan",
  regionEast: "Eastern Taiwan",
  regionIslands: "Outlying islands",
  regionWest: "Western Taiwan",
  regionNortheast: "Northeastern Taiwan",
  regionNorthwest: "Northwestern Taiwan",
  regionSoutheast: "Southeastern Taiwan",
  regionSouthwest: "Southwestern Taiwan",
  regionCentralSouth: "Central and southern Taiwan",
  counties: {
    "09007": "Lienchiang County",
    "09020": "Kinmen County",
    "10002": "Yilan County",
    "10004": "Hsinchu County",
    "10005": "Miaoli County",
    "10007": "Changhua County",
    "10008": "Nantou County",
    "10009": "Yunlin County",
    "10010": "Chiayi County",
    "10013": "Pingtung County",
    "10014": "Taitung County",
    "10015": "Hualien County",
    "10016": "Penghu County",
    "10017": "Keelung City",
    "10018": "Hsinchu City",
    "10020": "Chiayi City",
    "63000": "Taipei City",
    "64000": "Kaohsiung City",
    "65000": "New Taipei City",
    "66000": "Taichung City",
    "67000": "Tainan City",
    "68000": "Taoyuan City",
  },
};
