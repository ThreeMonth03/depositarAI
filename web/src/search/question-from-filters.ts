import type {
  FormatCondition,
  SearchState,
  TurnResult,
} from "../api/endpoints";
import { getMessages } from "../locale";
import { areaLabel, areas, regions } from "../map-area";
import {
  conditionChips,
  missingConditions,
  wholeUnits,
} from "../result-conditions";
import { queryTooLong } from "./question-texts";

function period(time: NonNullable<SearchState["time"]>) {
  const m = getMessages();
  const words = m.searchWording;
  const [start, end] = wholeUnits(time.start, time.end);
  if (!start) return end ? words.through(words.date(end)) : "";
  if (!end) return words.since(words.date(start));
  if (start === end) return words.date(start);
  if (start.length === 4 && end.length === 4) return m.yearRange(start, end);
  return words.range(words.date(start), words.date(end));
}

function place(key: string) {
  const m = getMessages();
  const [kind, code] = key.split(":");
  if (kind === "region" && Object.hasOwn(regions, code))
    return m.searchWording.only(areaLabel(key, m) ?? code);
  // Drawn areas have no name.
  if (!Object.hasOwn(areas, code)) return "";
  // Several counties have a 中正區. We have the names of districts only in
  // Chinese, and the search reads them in an English question too.
  const name =
    code.length === 8
      ? areas[code.slice(0, 5)].name + areas[code].name
      : areaLabel(`county:${code}`, m);
  if (!name) return "";
  if (kind === "county") return m.searchWording.only(name);
  if (kind === "near") return m.searchWording.near(name);
  return kind === "prefer" ? name : "";
}

function files(filter: FormatCondition, extension: boolean) {
  const m = getMessages();
  const words = m.searchWording;
  const display = (value: string) => (extension ? `.${value}` : value);
  const { include, exclude, mode } = filter;
  const parts: string[] = [];
  if (include.length) {
    const all = include.length > 1 && mode === "all";
    const names = include.map(display).join(all ? m.andLongJoin : m.orJoin);
    const text = extension ? words.extensions(names) : names;
    parts.push(all ? words.all(text) : text);
  }
  if (exclude.length) {
    const names = exclude.map(display).join(m.orJoin);
    parts.push(
      extension ? words.excludeExtensions(names) : words.exclude(names),
    );
  }
  return parts.join(words.separator);
}

function omissions(state: SearchState, location: string, time: string) {
  const m = getMessages();
  const omitted = conditionChips({
    ...state,
    time: null,
    formats: null,
    extensions: null,
    place: undefined,
  }).map(({ label }) => label());
  if (state.place && !location) {
    omitted.push(areaLabel(state.place, m) ?? m.areaFilter);
  }
  if (state.time && !time) omitted.push(m.timeFilter);
  if (state.unapplied_time) omitted.push(state.unapplied_time.text);
  return omitted;
}

/** Write a fresh question from committed values, never from the draft. */
export function questionFromFilters(
  state: SearchState,
  search?: TurnResult["search"],
) {
  const filters = search
    ? (search.applied_conditions ?? { time: null, formats: null, place: null })
    : state;
  const applied = {
    ...filters,
    place: filters.place ?? undefined,
    topic: state.topic,
    unapplied_time: state.unapplied_time,
  };
  const { separator, fileBreak } = getMessages().searchWording;
  const time = applied.time ? period(applied.time) : "";
  const location = applied.place ? place(applied.place) : "";
  const formats = applied.formats ? files(applied.formats, false) : "";
  const extensions = applied.extensions ? files(applied.extensions, true) : "";
  const fileWords = [formats, extensions].filter(Boolean).join(fileBreak);
  const text = [state.topic.trim(), location, time, fileWords]
    .filter(Boolean)
    .join(separator);
  const tooLong = queryTooLong(text);
  return {
    text: tooLong ? "" : text,
    tooLong,
    omitted: omissions(applied, location, time),
    notApplied: missingConditions(state, search).map(({ label }) => label()),
  };
}
