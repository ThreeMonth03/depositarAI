import { useEffect, useId, useMemo, useRef, useState } from "react";
import { localize, useMessages } from "./locale";
import MapCanvas from "./map-canvas";
import {
  areaLabel,
  areas,
  boxIssue,
  boxKey,
  isMapArea,
  MAX_BOX_DEGREES,
  regions,
} from "./map-area";
import type { Bounds } from "./map-area";
import "./map.css";

const counties = Object.entries(areas).filter(([code]) => code.length === 5);
const coordinates = ["west", "south", "east", "north"] as const;

function areaCodes(area?: string): Set<string> {
  const [kind, name] = area?.split(":") ?? [];
  if (kind === "region") return new Set(regions[name]);
  if (kind === "near" && areas[name])
    return new Set([name, ...areas[name].neighbors]);
  return new Set(kind === "prefer" || kind === "county" ? [name] : []);
}

function CoordinateForm({
  bounds,
  disabled,
  onDraw,
}: {
  bounds?: Bounds;
  disabled: boolean;
  onDraw: (bounds: Bounds) => void;
}) {
  const m = useMessages();
  const initialValues = () =>
    coordinates.map((_, index) =>
      bounds ? String(Number(bounds[index].toFixed(7))) : "",
    );
  const [fields, setFields] = useState(() => ({
    bounds,
    values: initialValues(),
  }));
  if (fields.bounds !== bounds) setFields({ bounds, values: initialValues() });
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
      onChange={() => setIssue(undefined)}
      onKeyDown={(event) => {
        if (event.key === "Enter" && event.target instanceof HTMLInputElement) {
          event.preventDefault();
          preview();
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
            defaultValue={bounds ? Number(bounds[index].toFixed(7)) : ""}
            required
          />
        </label>
      ))}
      <button type="button" className="condition-action" onClick={preview}>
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
  disabled,
  onSelect,
}: {
  current?: string;
  disabled: boolean;
  onSelect: (area: string | undefined) => void;
}) {
  const m = useMessages();
  const [area, setArea] = useState(current);
  const township =
    isMapArea(current) && current.startsWith("county:") ? current.slice(7) : "";
  const [view, setView] = useState<{ area: "world" | "taiwan" }>();
  const codes = useMemo(() => areaCodes(area), [area]);
  const [mode, setMode] = useState<"pan" | "draw">("pan");
  const [status, setStatus] = useState<"loading" | "ready" | "error">(
    "loading",
  );
  const [error, setError] = useState(false);
  const [fittedBounds, setFittedBounds] = useState<Bounds>();
  const [boundsFor, setBoundsFor] = useState(area);
  if (boundsFor !== area) {
    setBoundsFor(area);
    setFittedBounds(undefined);
  }

  function select(key?: string) {
    setError(false);
    setMode("pan");
    setArea(key);
    onSelect(key);
  }

  function draw(bounds: Bounds) {
    const key = boxKey(bounds);
    if (key) select(key);
    else setError(true);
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
            {mode === "draw" ? m.mapCancelDraw : m.mapDraw}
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
            type="button"
            className="condition-action"
            disabled={status !== "ready"}
            onClick={() => setView({ area: "taiwan" })}
          >
            {m.mapTaiwan}
          </button>
          <label>
            {m.chooseCounty}
            <select
              value={area?.startsWith("county:") ? area.slice(7) : ""}
              onChange={(event) => {
                if (event.target.value) select(`county:${event.target.value}`);
                else select();
              }}
              disabled={disabled}
            >
              <option value="">{m.chooseOption}</option>
              {township.length === 8 && (
                <option value={township}>{areaLabel(current)}</option>
              )}
              {counties.map(([code]) => (
                <option key={code} value={code}>
                  {areaLabel(`county:${code}`)}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            className="condition-action"
            onClick={() => select()}
            disabled={disabled || !area}
          >
            {m.selectMapAreaClear}
          </button>
        </div>
        <CoordinateForm
          bounds={fittedBounds}
          disabled={disabled}
          onDraw={draw}
        />
      </div>
      <div className="map-feedback" role="status">
        {status === "loading" && m.mapLoading}
        {status === "error" && m.mapUnavailable}
        {area && m.mapSelected(areaLabel(area) ?? "")}
        {mode === "draw" && <> {m.mapDrawHint}</>}
      </div>
      {error && <p role="alert">{m.mapInvalidArea(MAX_BOX_DEGREES)}</p>}
      <MapCanvas
        area={area}
        codes={codes}
        drawing={!disabled && mode === "draw"}
        view={view}
        onDraw={draw}
        onBounds={setFittedBounds}
        onReady={setStatus}
      />
    </div>
  );
}
