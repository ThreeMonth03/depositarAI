import { useMemo, useState } from "react";
import type { FormEvent } from "react";
import MapCanvas from "./map-canvas";
import { boxKey, MAX_BOX_DEGREES } from "./map-area";
import type { Bounds } from "./map-area";
import areaData from "./assets/map-areas.json";
import "./map.css";

const areas = areaData.areas as Record<
  string,
  { name: string; neighbors: string[] }
>;
const regions = areaData.regions as Record<string, string[]>;
const counties = Object.entries(areas).filter(([code]) => code.length === 5);
const coordinates = ["西界經度", "南界緯度", "東界經度", "北界緯度"] as const;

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
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    onDraw(coordinates.map((name) => Number(data.get(name))) as Bounds);
  }
  return (
    <form onSubmit={submit}>
      <fieldset className="map-coordinates" disabled={disabled}>
        <legend>輸入框選座標（十進位度）</legend>
        {coordinates.map((name, index) => (
          <label key={name}>
            {name}
            <input
              type="number"
              step="any"
              min={index % 2 ? -90 : -180}
              max={index % 2 ? 90 : 180}
              name={name}
              defaultValue={bounds ? Number(bounds[index].toFixed(7)) : ""}
              required
            />
          </label>
        ))}
        <button type="submit">套用座標</button>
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
  const codes = useMemo(() => areaCodes(area), [area]);
  const [mode, setMode] = useState<"pan" | "draw">("pan");
  const [status, setStatus] = useState<"loading" | "ready" | "error">(
    "loading",
  );
  const [error, setError] = useState("");
  const [county, setCounty] = useState("");
  const [fittedBounds, setFittedBounds] = useState<Bounds>();
  const [boundsFor, setBoundsFor] = useState(area);
  if (boundsFor !== area) {
    setBoundsFor(area);
    setFittedBounds(undefined);
  }

  function select(key: string) {
    setError("");
    setMode("pan");
    onSelect(key);
  }

  function draw(bounds: Bounds) {
    const key = boxKey(bounds);
    if (key) select(key);
    else
      setError(
        `請輸入有效範圍，每邊最長 ${MAX_BOX_DEGREES}°，且範圍不可跨越換日線。`,
      );
  }

  return (
    <section className="map-search" aria-label="地圖範圍">
      <div className="map-actions">
        <button
          type="button"
          aria-pressed={mode === "draw"}
          onClick={() => setMode(mode === "draw" ? "pan" : "draw")}
          disabled={disabled || status !== "ready"}
        >
          {mode === "draw" ? "取消框選" : "框選範圍"}
        </button>
        {onClear && (
          <button type="button" onClick={onClear} disabled={disabled}>
            清除地區
          </button>
        )}
      </div>
      <div className="map-feedback" role="status">
        {status === "loading" && "載入地圖…"}
        {status === "error" && "地圖無法載入。仍可選縣市或輸入座標。"}
        {staged && "已選取範圍。輸入搜尋主題以查詢這個地區。"}
        {mode === "draw" && "在地圖上從一角拖曳至對角。"}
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
          選擇縣市
          <select
            value={county}
            onChange={(event) => setCounty(event.target.value)}
            disabled={disabled}
          >
            <option value="">請選擇</option>
            {counties.map(([code, { name }]) => (
              <option key={code} value={code}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <button type="submit" disabled={disabled || !county}>
          套用縣市
        </button>
      </form>
      <CoordinateForm
        key={fittedBounds?.join(",") ?? area ?? ""}
        bounds={fittedBounds}
        disabled={disabled}
        onDraw={draw}
      />
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
