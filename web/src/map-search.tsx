import leafletLicense from "leaflet/LICENSE?url&no-inline";
import type { ComponentProps } from "react";
import { lazy, Suspense, useEffect, useId, useRef, useState } from "react";

import { isEnter } from "./enter-key";
import { localize, useMessages, usesTaiwan } from "./locale";
import type { Bounds } from "./map-area";
import {
  areaLabel,
  areas,
  boxCoordinates,
  boxIssue,
  boxKey,
  coordinates,
  isMapArea,
  MAX_BOX_DEGREES,
} from "./map-area";
import { loadMap } from "./preload";

import "./map.css";

const MapCanvas = lazy(() => loadMap().catch(() => ({ default: MissingMap })));

/** Say that the map is missing. The counties and coordinates still work. */
function MissingMap({ onReady }: { onReady: (status: "error") => void }) {
  useEffect(() => {
    onReady("error");
  }, [onReady]);
  return <></>;
}

const counties = Object.entries(areas).filter(([code]) => code.length === 5);

function MapViewport({
  message,
  ...props
}: ComponentProps<typeof MapCanvas> & { message: string }) {
  const m = useMessages();
  return (
    <>
      <div className="map-viewport">
        <Suspense>
          <MapCanvas {...props} />
        </Suspense>
        {message && (
          <div className="map-load-status" aria-hidden="true">
            {message}
          </div>
        )}
      </div>
      <div className="map-attribution">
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

export function CoverageMap({
  area,
  coverage,
  label,
}: {
  area?: string;
  coverage: string[];
  label: string;
}) {
  const m = useMessages();
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<"ready" | "error">();
  const message =
    status === "error"
      ? m.coverageUnavailable
      : status === "ready"
        ? ""
        : m.mapLoading;
  return (
    <details
      className="card-coverage"
      name="dataset-coverage"
      onToggle={(event) => {
        setOpen(event.currentTarget.open);
        setStatus(undefined);
      }}
    >
      <summary>{m.showCoverage}</summary>
      {open && (
        <>
          <p>
            {m.countiesTouched} · {label}
          </p>
          <span className="sr-only" role="status">
            {message}
          </span>
          <MapViewport
            area={area}
            coverage={coverage}
            onReady={setStatus}
            message={message}
          />
        </>
      )}
    </details>
  );
}

function CoordinateForm({
  bounds,
  disabled,
  onDraw,
  onInvalidate,
}: {
  bounds?: Bounds;
  disabled: boolean;
  onDraw: (bounds: Bounds) => void;
  onInvalidate: () => void;
}) {
  const m = useMessages();
  const [editing, setEditing] = useState(false);
  const [defaultBounds, setDefaultBounds] = useState(bounds);
  // The map can supply defaults while the user is selecting or typing a value.
  if (!editing && defaultBounds !== bounds) setDefaultBounds(bounds);
  const [issue, setIssue] = useState<ReturnType<typeof boxIssue>>();
  const inputs = useRef<(HTMLInputElement | null)[]>([]);
  const errorId = useId();
  useEffect(() => {
    if (issue) inputs.current[issue.fields[0]]?.focus();
  }, [issue]);

  function preview() {
    if (!inputs.current.every((input) => input?.reportValidity())) return;
    const next = inputs.current.map((input) => input!.valueAsNumber) as Bounds;
    const problem = boxIssue(next);
    setIssue(problem);
    if (!problem) onDraw(next);
  }
  return (
    <fieldset
      className="condition-fields map-coordinates"
      disabled={disabled}
      onChange={() => {
        setIssue(undefined);
        onInvalidate();
      }}
      onFocus={() => setEditing(true)}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) {
          setEditing(false);
        }
      }}
      onKeyDown={(event) => {
        if (isEnter(event) && event.target instanceof HTMLInputElement) {
          event.preventDefault();
          if (!event.repeat) preview();
        }
      }}
    >
      <legend>{m.mapCoordinateLegend}</legend>
      {coordinates.map((name, index) => (
        <label key={name}>
          {m.mapCoordinates[name]}
          <input
            type="number"
            step="any"
            min={index % 2 ? -90 : -180}
            max={index % 2 ? 90 : 180}
            name={name}
            ref={(input) => {
              inputs.current[index] = input;
            }}
            aria-invalid={issue?.fields.includes(index) || undefined}
            aria-describedby={
              issue?.fields.includes(index) ? errorId : undefined
            }
            defaultValue={
              defaultBounds ? Number(defaultBounds[index].toFixed(7)) : ""
            }
            required
          />
        </label>
      ))}
      <button
        type="button"
        className="condition-action"
        onPointerDown={(event) => {
          // A late summary above the editor can move this button mid-click.
          if (event.pointerType === "mouse" && event.button === 0) {
            event.currentTarget.setPointerCapture(event.pointerId);
          }
        }}
        onPointerMove={(event) => {
          const button = event.currentTarget;
          if (
            event.pointerType === "mouse" &&
            button.hasPointerCapture(event.pointerId) &&
            !button.contains(
              document.elementFromPoint(event.clientX, event.clientY),
            )
          ) {
            button.releasePointerCapture(event.pointerId);
          }
        }}
        onClick={preview}
      >
        {m.applyCoordinates}
      </button>
      {issue && (
        <p className="coordinate-error" id={errorId} role="alert">
          {localize(issue.text, m)}
        </p>
      )}
    </fieldset>
  );
}

export default function MapSearch({
  current,
  removedBox,
  pending,
  disabled,
  onSelect,
  onInvalidate,
}: {
  current?: string;
  removedBox?: string;
  pending: boolean;
  disabled: boolean;
  onSelect: (area: string | undefined) => void;
  onInvalidate: () => void;
}) {
  const m = useMessages();
  const [area, setArea] = useState(current);
  const removingBox = !area && current?.startsWith("bbox:");
  const county = useRef<HTMLSelectElement>(null);
  const township =
    isMapArea(current) && current.startsWith("county:") ? current.slice(7) : "";
  const [view, setView] = useState<{ area: "world" | "taiwan" }>();
  const [mode, setMode] = useState<"pan" | "draw">("pan");
  const [status, setStatus] = useState<"loading" | "ready" | "error">(
    "loading",
  );
  const loadMessage =
    status === "loading"
      ? m.mapLoading
      : status === "error"
        ? m.mapUnavailable
        : "";
  const [refused, setRefused] = useState<"drawn" | "visible">();
  const visibleBounds = useRef<() => Bounds | undefined>(null);
  const [fittedBounds, setFittedBounds] = useState<Bounds>();
  const [boundsFor, setBoundsFor] = useState(area);
  if (boundsFor !== area) {
    setBoundsFor(area);
    setFittedBounds(undefined);
  }

  function select(key?: string) {
    setRefused(undefined);
    setMode("pan");
    setArea(key);
    onSelect(key);
  }

  function focusCoordinates(button: HTMLButtonElement) {
    const west = button.form?.querySelector<HTMLInputElement>('[name="west"]');
    west?.focus();
  }

  function draw(bounds: Bounds, source: "drawn" | "visible" = "drawn") {
    const key = boxKey(bounds);
    if (key) select(key);
    else {
      onInvalidate();
      setRefused(source);
    }
  }

  return (
    <div className="map-search">
      <div className="map-toolbar">
        <div className="condition-fields map-actions">
          <button
            type="button"
            className="condition-action"
            aria-pressed={mode === "draw"}
            onClick={() => setMode(mode === "draw" ? "pan" : "draw")}
            disabled={disabled || status !== "ready"}
          >
            {mode === "draw" && <span aria-hidden="true">✓ </span>}
            {mode === "draw" ? m.mapCancelDraw : m.mapDraw}
          </button>
          <button
            type="button"
            className="condition-action"
            disabled={disabled || status !== "ready"}
            onClick={() => {
              const bounds = visibleBounds.current?.();
              if (bounds) draw(bounds, "visible");
            }}
          >
            {m.useVisibleArea}
          </button>
          <button
            type="button"
            className="condition-action"
            disabled={status !== "ready"}
            onClick={() => setView({ area: "world" })}
          >
            {m.mapWorld}
          </button>
          <button
            hidden={!usesTaiwan()}
            type="button"
            className="condition-action"
            disabled={status !== "ready"}
            onClick={() => setView({ area: "taiwan" })}
          >
            {m.mapTaiwan}
          </button>
          <label hidden={!usesTaiwan()}>
            {m.chooseCounty}
            <select
              ref={county}
              value={area?.startsWith("county:") ? area.slice(7) : ""}
              onChange={(event) => {
                if (event.target.value) select(`county:${event.target.value}`);
                else select();
              }}
              disabled={disabled}
            >
              <option value="">{m.chooseOption}</option>
              {township.length === 8 && (
                <option value={township}>{areaLabel(current, m)}</option>
              )}
              {counties.map(([code]) => (
                <option key={code} value={code}>
                  {areaLabel(`county:${code}`, m)}
                </option>
              ))}
            </select>
          </label>
          {!current && removedBox && (
            <button
              type="button"
              className="condition-action"
              disabled={disabled || (pending && area === removedBox)}
              onClick={(event) => {
                focusCoordinates(event.currentTarget);
                select(removedBox);
              }}
            >
              {m.restoreArea}
            </button>
          )}
          <button
            type="button"
            className="condition-action"
            onClick={(event) => {
              // Clearing the selection disables this button.
              if (document.activeElement === event.currentTarget) {
                if (usesTaiwan()) county.current?.focus();
                else focusCoordinates(event.currentTarget);
              }
              select();
            }}
            disabled={disabled || (!area && (!removingBox || pending))}
          >
            {current?.startsWith("bbox:")
              ? m.withoutArea
              : m.selectMapAreaClear}
          </button>
        </div>
        <CoordinateForm
          bounds={fittedBounds}
          disabled={disabled}
          onDraw={draw}
          onInvalidate={onInvalidate}
        />
      </div>
      <div role="status">
        <span className="sr-only">{loadMessage}</span>
        {(area || removingBox || mode === "draw") && (
          <div className="map-feedback">
            {removingBox && m.withoutArea}
            {area && m.mapSelected(areaLabel(area, m) ?? "")}
            {area?.startsWith("bbox:") && (
              <span className="sr-only">{boxCoordinates(area, m)}</span>
            )}
            {mode === "draw" && <> {m.mapDrawHint}</>}
          </div>
        )}
      </div>
      {refused && (
        <p role="alert">
          {refused === "visible"
            ? m.mapVisibleTooLarge(MAX_BOX_DEGREES)
            : m.mapInvalidArea(MAX_BOX_DEGREES)}
        </p>
      )}
      <MapViewport
        ref={visibleBounds}
        area={area}
        drawing={!disabled && mode === "draw"}
        view={view}
        onDraw={draw}
        onBounds={setFittedBounds}
        onReady={setStatus}
        message={loadMessage}
      />
    </div>
  );
}
