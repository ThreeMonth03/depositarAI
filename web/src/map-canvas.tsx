import type { FeatureCollection, Geometry } from "geojson";
import * as L from "leaflet";
import type { PointerEvent, Ref } from "react";
import { useEffect, useImperativeHandle, useRef } from "react";

import basemapURL from "./assets/basemap.json.gz?url";
import { initialMap, useMessages, usesTaiwan } from "./locale";
import type { Bounds } from "./map-area";
import { areas, regions } from "./map-area";

import "leaflet/dist/leaflet.css";

const world = L.latLngBounds([-90, -180], [90, 180]);
const taiwan = L.latLngBounds([21.8, 117.9], [26.4, 122.1]);
const reducedMotion = "(prefers-reduced-motion: reduce)";
const panOffsets: Partial<Record<string, [number, number]>> = {
  ArrowLeft: [-80, 0],
  ArrowRight: [80, 0],
  ArrowUp: [0, -80],
  ArrowDown: [0, 80],
};
const highlight = {
  className: "map-selection",
  weight: 2,
  // Keep the zoom border and the underlying boundaries legible over water.
  fillOpacity: 0.08,
};
type GeometryGroup = FeatureCollection<Geometry, { name: string }>;

let cachedBasemap: Promise<GeometryGroup> | undefined;
function loadBasemap() {
  cachedBasemap ??= fetch(basemapURL)
    .then(async (response) => {
      if (!response.ok || !response.body)
        throw new Error("basemap_unavailable");
      const stream = response.body.pipeThrough(new DecompressionStream("gzip"));
      return (await new Response(stream).json()) as GeometryGroup;
    })
    .catch((error) => {
      cachedBasemap = undefined;
      throw error;
    });
  return cachedBasemap;
}

function fromLeaflet(bounds: L.LatLngBounds): Bounds {
  return [
    Math.max(-180, bounds.getWest()),
    Math.max(-90, bounds.getSouth()),
    Math.min(180, bounds.getEast()),
    Math.min(90, bounds.getNorth()),
  ];
}

function mapBounds(bounds: Bounds): L.LatLngBounds {
  const [west, south, east, north] = bounds;
  return L.latLngBounds([south, west], [north, east]);
}

function areaCodes(area: string): Set<string> {
  const [kind, name] = area.split(":");
  if (kind === "region") return new Set(regions[name]);
  if (kind === "near" && Object.hasOwn(areas, name))
    return new Set([name, ...areas[name].neighbors]);
  return new Set(kind === "prefer" || kind === "county" ? [name] : []);
}

function areaLayer(key: string, data: GeometryGroup) {
  if (key.startsWith("bbox:")) {
    return L.rectangle(
      mapBounds(key.slice(5).split(",").map(Number) as Bounds),
      {
        ...highlight,
        interactive: false,
      },
    );
  }
  if (key.startsWith("radius:")) {
    const [lon, lat, radius] = key.slice(7).split(",").map(Number);
    return L.circle([lat, lon], {
      ...highlight,
      radius: radius * 1000,
      interactive: false,
    });
  }
  const codes = areaCodes(key);
  return L.geoJSON(data, {
    filter: (feature) => codes.has(String(feature.id)),
    style: { ...highlight, weight: 1 },
    interactive: false,
  });
}

function coverageLayer(data: GeometryGroup, counties: string[]) {
  const codes = new Set(counties);
  return L.geoJSON(data, {
    filter: (feature) => codes.has(String(feature.id)),
    style: { className: "map-coverage", weight: 1, fillOpacity: 0.45 },
    interactive: false,
  });
}

export default function MapCanvas({
  ref,
  area,
  coverage,
  drawing = false,
  view,
  onDraw,
  onBounds,
  onReady,
}: {
  ref?: Ref<() => Bounds | undefined>;
  area?: string;
  coverage?: string[];
  drawing?: boolean;
  view?: { area: "world" | "taiwan" };
  onDraw?: (bounds: Bounds) => void;
  onBounds?: (bounds: Bounds) => void;
  onReady: (status: "ready" | "error") => void;
}) {
  const m = useMessages();
  const surface = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const start = useRef<L.LatLng | null>(null);
  const preview = useRef<L.Rectangle | null>(null);

  useImperativeHandle(
    ref,
    () => () => {
      const instance = map.current;
      return instance ? fromLeaflet(instance.getBounds()) : undefined;
    },
    [],
  );

  useEffect(() => {
    const motion = window.matchMedia(reducedMotion);
    const instance = L.map(surface.current!, {
      crs: L.CRS.EPSG4326,
      attributionControl: false,
      zoomControl: false,
      maxBounds: world,
      maxBoundsViscosity: 1,
      minZoom: -1,
      zoomSnap: 0.5,
      maxZoom: 12,
      scrollWheelZoom: false,
      boxZoom: false,
      inertia: !motion.matches,
      zoomAnimation: !motion.matches,
    });
    const bounds = initialMap();
    const first = usesTaiwan() ? taiwan : world;
    instance.fitBounds(bounds ? mapBounds(bounds) : first, { animate: false });
    const updateMotion = () => {
      instance.stop();
      instance.options.inertia = !motion.matches;
    };
    motion.addEventListener("change", updateMotion);
    const size = new ResizeObserver(() =>
      instance.invalidateSize({ animate: false }),
    );
    size.observe(surface.current!);
    map.current = instance;
    void loadBasemap().then(
      (data) => {
        if (map.current !== instance) return;
        L.geoJSON(data, {
          style: (feature) => {
            const id = String(feature?.id);
            if (/^\d{8}$/.test(id))
              return {
                className: "map-land map-boundary",
                weight: 0.75,
                fillOpacity: 1,
              };
            if (/^\d{5}$/.test(id))
              return { className: "map-boundary", weight: 1.3, fill: false };
            return {
              className: "map-land map-boundary",
              weight: 1.2,
              fillOpacity: 1,
            };
          },
          interactive: false,
        }).addTo(instance);
        onReady("ready");
      },
      () => {
        if (map.current === instance) onReady("error");
      },
    );
    return () => {
      motion.removeEventListener("change", updateMotion);
      size.disconnect();
      map.current = null;
      instance.remove();
    };
  }, [onReady]);

  useEffect(() => {
    const instance = map.current;
    if (!instance) return undefined;
    const control = L.control
      .zoom({ zoomInTitle: m.mapZoomIn, zoomOutTitle: m.mapZoomOut })
      .addTo(instance);
    return () => {
      control.remove();
    };
  }, [m.mapZoomIn, m.mapZoomOut, onReady]);

  useEffect(() => {
    const instance = map.current;
    if (!instance) return undefined;
    if (drawing) {
      instance.dragging.disable();
      instance.touchZoom.disable();
    } else {
      instance.dragging.enable();
      instance.touchZoom.enable();
    }
    return () => {
      start.current = null;
      preview.current?.remove();
      preview.current = null;
    };
  }, [drawing]);

  useEffect(() => {
    const instance = map.current;
    if (!instance || (!area && !coverage)) return undefined;
    let active = true;
    let shading: L.GeoJSON | undefined;
    let selection: ReturnType<typeof areaLayer> | undefined;
    void loadBasemap().then(
      (data) => {
        if (!active) return;
        if (coverage) shading = coverageLayer(data, coverage).addTo(instance);
        if (area) selection = areaLayer(area, data).addTo(instance);
        selection?.bringToFront();
        const bounds = (selection ?? shading)?.getBounds();
        if (bounds?.isValid()) {
          instance.fitBounds(bounds, {
            padding: [24, 24],
            maxZoom: 11,
            animate: false,
          });
          onBounds?.(fromLeaflet(bounds));
        }
      },
      () => {},
    );
    return () => {
      active = false;
      selection?.remove();
      shading?.remove();
    };
  }, [area, coverage, onBounds]);

  function position(event: PointerEvent<HTMLDivElement>) {
    return map.current!.mouseEventToLatLng(event.nativeEvent);
  }

  useEffect(() => {
    if (!view) return;
    map.current?.fitBounds(view.area === "world" ? world : taiwan, {
      animate: window.matchMedia(reducedMotion).matches ? false : undefined,
    });
  }, [view]);

  return (
    <div
      className="map-canvas"
      data-drawing={drawing}
      ref={surface}
      role="region"
      aria-label={coverage ? m.countiesTouched : m.mapRegion}
      onKeyDown={(event) => {
        const target = event.target as HTMLElement;
        if (event.key === " " && target.matches(".leaflet-control-zoom a")) {
          event.preventDefault();
          target.click();
        }
        if (
          target !== event.currentTarget ||
          event.altKey ||
          event.ctrlKey ||
          event.metaKey ||
          !window.matchMedia(reducedMotion).matches
        )
          return;
        const offset = panOffsets[event.key];
        if (!offset || !map.current) return;
        event.preventDefault();
        event.stopPropagation();
        const step = L.point(offset).multiplyBy(event.shiftKey ? 3 : 1);
        const next = map.current.project(map.current.getCenter()).add(step);
        map.current.panTo(map.current.unproject(next), { animate: false });
      }}
      onPointerDown={(event) => {
        if (
          !drawing ||
          !event.isPrimary ||
          event.button !== 0 ||
          !map.current ||
          (event.target as HTMLElement).closest(".leaflet-control")
        )
          return;
        start.current = position(event);
        event.currentTarget.setPointerCapture(event.pointerId);
        preview.current = L.rectangle(
          L.latLngBounds(start.current, start.current),
          { ...highlight, interactive: false, dashArray: "5 4" },
        ).addTo(map.current);
      }}
      onPointerMove={(event) => {
        if (start.current && preview.current && event.isPrimary)
          preview.current.setBounds(
            L.latLngBounds(start.current, position(event)),
          );
      }}
      onPointerUp={(event) => {
        if (!start.current || !event.isPrimary) return;
        const bounds = L.latLngBounds(start.current, position(event));
        start.current = null;
        preview.current?.remove();
        preview.current = null;
        onDraw?.(fromLeaflet(bounds));
      }}
      onLostPointerCapture={() => {
        start.current = null;
        preview.current?.remove();
        preview.current = null;
      }}
    />
  );
}
