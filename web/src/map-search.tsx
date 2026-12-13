import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import { localize, useMessages } from "./locale";
import MapCanvas from "./map-canvas";
import {
  areaLabel,
  areas,
  boxIssue,
  boxKey,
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
  const [issue, setIssue] = useState<ReturnType<typeof boxIssue>>();
  const inputs = useRef<(HTMLInputElement | null)[]>([]);
  const errorId = useId();
  useEffect(() => {
    if (issue) inputs.current[issue.fields[0]]?.focus();
  }, [issue]);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const next = coordinates.map((name) => Number(data.get(name))) as Bounds;
    const problem = boxIssue(next);
    setIssue(problem);
    if (!problem) onDraw(next);
  }
  return (
    <form onSubmit={submit} onChange={() => setIssue(undefined)}>
      <fieldset className="map-coordinates" disabled={disabled}>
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
        <button type="submit">{m.applyCoordinates}</button>
        {issue && (
          <p className="coordinate-error" id={errorId} role="alert">
            {localize(issue.text, m)}
          </p>
        )}
      </fieldset>
    </form>
  );
}

export default function MapSearch({
  area,
  staged,
  disabled,
  onSelect,
  onClear,
}: {
  area?: string;
  staged: boolean;
  disabled: boolean;
  onSelect: (area: string) => void;
  onClear?: () => void;
}) {
  const m = useMessages();
  const codes = useMemo(() => areaCodes(area), [area]);
  const [mode, setMode] = useState<"pan" | "draw">("pan");
  const [status, setStatus] = useState<"loading" | "ready" | "error">(
    "loading",
  );
  const [error, setError] = useState(false);
  const [county, setCounty] = useState("");
  const [fittedBounds, setFittedBounds] = useState<Bounds>();
  const [boundsFor, setBoundsFor] = useState(area);
  if (boundsFor !== area) {
    setBoundsFor(area);
    setFittedBounds(undefined);
  }

  function select(key: string) {
    setError(false);
    setMode("pan");
    onSelect(key);
  }

  function draw(bounds: Bounds) {
    const key = boxKey(bounds);
    if (key) select(key);
    else setError(true);
  }

  return (
    <section className="map-search" aria-label={m.mapArea}>
      <div className="map-actions">
        <button
          type="button"
          aria-pressed={mode === "draw"}
          onClick={() => setMode(mode === "draw" ? "pan" : "draw")}
          disabled={disabled || status !== "ready"}
        >
          {mode === "draw" ? m.mapCancelDraw : m.mapDraw}
        </button>
        {onClear && (
          <button type="button" onClick={onClear} disabled={disabled}>
            {m.selectMapAreaClear}
          </button>
        )}
      </div>
      <div className="map-feedback" role="status">
        {status === "loading" && m.mapLoading}
        {status === "error" && m.mapUnavailable}
        {staged && m.mapSelected(areaLabel(area) ?? "")}
        {mode === "draw" && m.mapDrawHint}
      </div>
      <MapCanvas
        area={area}
        codes={codes}
        drawing={!disabled && mode === "draw"}
        onDraw={draw}
        onBounds={setFittedBounds}
        onReady={setStatus}
      />
      <form
        className="map-county"
        onSubmit={(event) => {
          event.preventDefault();
          if (county) select(`county:${county}`);
        }}
      >
        <label>
          {m.chooseCounty}
          <select
            value={county}
            onChange={(event) => setCounty(event.target.value)}
            disabled={disabled}
          >
            <option value="">{m.chooseOption}</option>
            {counties.map(([code]) => (
              <option key={code} value={code}>
                {areaLabel(`county:${code}`)}
              </option>
            ))}
          </select>
        </label>
        <button type="submit" disabled={disabled || !county}>
          {m.applyCounty}
        </button>
      </form>
      <CoordinateForm
        key={fittedBounds?.join(",") ?? area ?? ""}
        bounds={fittedBounds}
        disabled={disabled}
        onDraw={draw}
      />
      {error && <p role="alert">{m.mapInvalidArea(MAX_BOX_DEGREES)}</p>}
    </section>
  );
}
