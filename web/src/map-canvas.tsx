import { useMessages } from "./locale";
import { useEffect, useRef } from "react";
import type { PointerEvent } from "react";
import * as L from "leaflet";
import type { FeatureCollection, Geometry } from "geojson";
import basemapURL from "./assets/basemap.json.gz?url";
import "leaflet/dist/leaflet.css";
import leafletLicense from "leaflet/LICENSE?url&no-inline";
import type { Bounds } from "./map-area";

const world = L.latLngBounds([-90, -180], [90, 180]);
const taiwan = L.latLngBounds([21.8, 117.9], [26.4, 122.1]);
const reducedMotion = "(prefers-reduced-motion: reduce)";
const panOffsets: Record<string, [number, number]> = {
  ArrowLeft: [-80, 0],
  ArrowRight: [80, 0],
  ArrowUp: [0, -80],
  ArrowDown: [0, 80],
};
const highlight = {
  className: "map-selection",
  color: "#16644d",
  weight: 2,
  fillOpacity: 0.24,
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

function areaLayer(key: string, data: GeometryGroup, codes: Set<string>) {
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
  return L.geoJSON(data, {
    filter: (feature) => codes.has(String(feature.id)),
    style: { ...highlight, weight: 1 },
    interactive: false,
  });
}

export default function MapCanvas({
  area,
  codes,
  drawing,
  onDraw,
  onBounds,
  onReady,
}: {
  area?: string;
  codes: Set<string>;
  drawing: boolean;
  onDraw: (bounds: Bounds) => void;
  onBounds: (bounds: Bounds) => void;
  onReady: (status: "ready" | "error") => void;
}) {
  const m = useMessages();
  const surface = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const start = useRef<L.LatLng | null>(null);
  const preview = useRef<L.Rectangle | null>(null);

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
    instance.fitBounds(taiwan, { animate: false });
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
                color: "#9aaea2",
                weight: 0.75,
                fillColor: "#f2f4e8",
                fillOpacity: 1,
              };
            if (/^\d{5}$/.test(id))
              return { color: "#607d70", weight: 1.3, fill: false };
            return {
              color: "#607d70",
              weight: 1.2,
              fillColor: "#f2f4e8",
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
    if (!instance) return;
    const control = L.control
      .zoom({ zoomInTitle: m.mapZoomIn, zoomOutTitle: m.mapZoomOut })
      .addTo(instance);
    return () => {
      control.remove();
    };
  }, [m.mapZoomIn, m.mapZoomOut, onReady]);

  useEffect(() => {
    const instance = map.current;
    if (!instance) return;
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
    if (!area || !instance) return;
    let active = true;
    let selection: ReturnType<typeof areaLayer> | undefined;
    void loadBasemap().then(
      (data) => {
        if (!active) return;
        selection = areaLayer(area, data, codes).addTo(instance);
        selection.bringToFront();
        const bounds = selection.getBounds();
        if (bounds.isValid()) {
          instance.fitBounds(bounds, {
            padding: [24, 24],
            maxZoom: 11,
            animate: false,
          });
          onBounds(fromLeaflet(bounds));
        }
      },
      () => {},
    );
    return () => {
      active = false;
      selection?.remove();
    };
  }, [area, codes, onBounds]);

  function position(event: PointerEvent<HTMLDivElement>) {
    return map.current!.mouseEventToLatLng(event.nativeEvent);
  }

  function fit(bounds: L.LatLngBounds) {
    map.current?.fitBounds(bounds, {
      animate: window.matchMedia(reducedMotion).matches ? false : undefined,
    });
  }

  return (
    <>
      <div
        className="map-canvas"
        data-drawing={drawing}
        ref={surface}
        role="region"
        aria-label={m.mapRegion}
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
          onDraw(fromLeaflet(bounds));
        }}
        onLostPointerCapture={() => {
          start.current = null;
          preview.current?.remove();
          preview.current = null;
        }}
      />
      <div className="map-attribution">
        <button type="button" onClick={() => fit(world)}>
          {m.mapWorld}
        </button>
        <button type="button" onClick={() => fit(taiwan)}>
          {m.mapTaiwan}
        </button>
        <span>
          <a
            href={leafletLicense}
            download="Leaflet-LICENSE.txt"
            aria-label={m.mapLeafletLicense}
          >
            Leaflet
          </a>
          {m.mapAttribution}
        </span>
      </div>
    </>
  );
}
