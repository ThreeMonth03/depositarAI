import type {
  Card,
  CatalogField,
  ConditionEditor,
  ConditionField,
  ConditionSet,
  FormatCondition,
  InferredLanguage,
  SearchConditions,
  SearchState,
  TemporalCoverage,
  TurnResult,
} from "./api/endpoints";
import { catalogFields, conditionFields } from "./api/endpoints";
import type { ConditionChip } from "./condition-editor";
import { getLocale, getMessages } from "./locale";
import { areaLabel, boxCoordinates, isAreaPreference } from "./map-area";

type Filters = Pick<
  SearchState,
  "time" | "formats" | "extensions" | CatalogField
>;

const languageNames = new Map<string, Intl.DisplayNames>();

export function valueLabel(field: CatalogField, value: string): string {
  const labels: Partial<Record<string, string>> =
    getMessages().valueLabels[field];
  if (Object.hasOwn(labels, value)) return labels[value] ?? value;
  if (field !== "language") return value;
  const locale = getLocale() === "zh-TW" ? "zh-Hant-TW" : "en";
  try {
    let display = languageNames.get(locale);
    if (!display) {
      display = new Intl.DisplayNames(locale, {
        type: "language",
        fallback: "none",
      });
      languageNames.set(locale, display);
    }
    return display.of(value) ?? value;
  } catch {
    return value;
  }
}

export const languageLabel = (value: string) => valueLabel("language", value);

function lastDay(year: number, month: number): number {
  return new Date(Date.UTC(year, month, 0)).getUTCDate();
}

/** The first or last day of a year, a month or a day. */
export function boundaryDay(value: string, end: boolean): string {
  const parts = value.split("-");
  const [year, month] = parts;
  if (!month) return `${year}-${end ? "12-31" : "01-01"}`;
  const date =
    parts.at(2) ?? (end ? String(lastDay(Number(year), Number(month))) : "1");
  return `${year}-${month.padStart(2, "0")}-${date.padStart(2, "0")}`;
}

const timeBound = (value: string | null, end: boolean) =>
  value && boundaryDay(value, end);

// Write an interval in the coarsest whole unit it covers: 2035-01-01 to
// 2035-12-31 is "2035", 2024-03-01 to 2024-03-31 is "2024-03".
// This function is older than the limit. Its ceiling in web/eslint.config.js
// keeps it from growing.
// eslint-disable-next-line complexity
export function wholeUnits(
  start: string | null,
  end: string | null,
): [string | null, string | null] {
  const [s, e] = [start, end].map((value) => value?.split("-").map(Number));
  const year = (value: number) => String(value).padStart(4, "0");
  if (
    (!s || ((s[1] ?? 1) === 1 && (s[2] ?? 1) === 1)) &&
    (!e || ((e[1] ?? 12) === 12 && (e[2] ?? 31) === 31))
  )
    return [s ? year(s[0]) : null, e ? year(e[0]) : null];
  const month = (parts: number[]) =>
    `${year(parts[0])}-${String(parts[1]).padStart(2, "0")}`;
  if (
    (!s || (s.length > 1 && (s[2] ?? 1) === 1)) &&
    (!e || (e.length > 1 && (e[2] ?? 31) >= lastDay(e[0], e[1])))
  )
    return [s ? month(s) : null, e ? month(e) : null];
  return [start, end];
}

/** Send whole years as years, and any other bounds as they are. */
export function timeEdit(start: string, end: string) {
  const [first, last] = wholeUnits(
    start ? boundaryDay(start, false) : null,
    end ? boundaryDay(end, true) : null,
  );
  const year = (bound: string | null) =>
    bound ? Number(bound.slice(0, 4)) : null;
  const exact = [first, last].some((bound) => bound && bound.length > 4);
  return {
    group: "time" as const,
    start_year: year(first),
    end_year: year(last),
    ...(exact && { period: { start: first, end: last } }),
  };
}

function timeLabel(time: NonNullable<SearchState["time"]>) {
  const m = getMessages();
  const [start, end] = wholeUnits(time.start, time.end);
  if (start === null)
    return end === null ? m.anyTime : m.endsBy(m.calendarDate(end));
  const startLabel = m.calendarDate(start);
  if (end === null) return m.startsFrom(startLabel);
  const endLabel = m.calendarDate(end);
  if (startLabel === endLabel) return startLabel;
  if (start.length === 4 && end.length === 4) return m.yearRange(start, end);
  return m.dateRange(startLabel, endLabel);
}

function coverageDates({ start, end, status }: TemporalCoverage) {
  const m = getMessages();
  if (status === "absent" || status === "invalid") return undefined;
  if (status === "partial")
    return start !== null
      ? m.coverageMissingEnd(m.calendarDate(start))
      : end !== null
        ? m.coverageMissingStart(m.calendarDate(end))
        : undefined;
  return timeLabel({ start, end });
}

/** The dates of a dataset, and that they are only a year in its title. */
export function coverageLabel(coverage: TemporalCoverage, relation?: string) {
  const m = getMessages();
  const dates = coverageDates(coverage);
  const notes = [coverage.source === "title" && m.fromTitle, relation];
  const note = notes.filter(Boolean).join(m.listSeparator);
  return dates && note ? m.withNote(dates, note) : dates;
}

export type AppliedConditions = SearchConditions | null | undefined;

/** A preferred place affects order but doesn't filter the list. */
export function appliedFields(applied: AppliedConditions) {
  return conditionFields.filter(
    (field) =>
      applied?.[field] &&
      (field !== "place" || !isAreaPreference(applied.place)),
  );
}

type SearchConditionChip = ConditionChip & { value: string };

function markInferredLanguages(
  chips: ConditionChip[],
  cards: Card[],
  language: SearchConditions["language"],
): ConditionChip[] {
  if (!language) return chips;
  const inferred = new Set<InferredLanguage>();
  for (const card of cards) {
    if (
      !card.language?.length &&
      card.inferred_language &&
      card.condition_parts.language === "match"
    )
      inferred.add(card.inferred_language);
  }
  return chips.map((chip) => {
    const side =
      chip.group === "language_include"
        ? "include"
        : chip.group === "language_exclude"
          ? "exclude"
          : null;
    if (!side) return chip;
    const selected = language[side];
    const used = [...inferred].filter(
      (value) => side === "exclude" || selected.includes(value),
    );
    if (!used.length) return chip;
    const label = () => {
      const selectedLabels = selected.map(languageLabel);
      const different = used
        .map(languageLabel)
        .filter((item) => !selectedLabels.includes(item));
      return chip.label() + getMessages().inferredSuffix(different);
    };
    return { ...chip, label, descriptions: [label()] };
  });
}

// A format is declared by a resource. Extensions are literal filename endings.
function includedDescription(
  names: string[],
  all: boolean,
  extension: boolean,
) {
  const m = getMessages();
  if (!extension) return all ? m.formatAll(names) : m.formatAny(names);
  if (all) return m.extensionAll(names.join(m.andLongJoin));
  return m.extensionAny(names.join(m.orJoin));
}

// One chip per side. Keep the raw values for comparisons and add dots only
// to the text. The short label follows the current language when read.
function fileChips(
  group: "formats" | "extensions",
  { mode, include, exclude }: FormatCondition,
): SearchConditionChip[] {
  const m = getMessages();
  const extension = group === "extensions";
  const display = (values: string[]) =>
    extension ? values.map((value) => `.${value}`) : values;
  const chips: SearchConditionChip[] = [];
  if (include.length) {
    const names = display(include);
    const all = mode === "all" && names.length > 1;
    chips.push({
      group: `${group}_include`,
      label: () => {
        const current = getMessages();
        const text = names.join(
          mode === "all" ? current.andJoin : current.orJoin,
        );
        return extension ? current.extensionLabel(text) : text;
      },
      descriptions: [includedDescription(names, all, extension)],
      value: JSON.stringify([mode, ...byCodeUnit(include)]),
    });
  }
  if (exclude.length) {
    const names = display(exclude);
    const text = names.join(m.listSeparator);
    chips.push({
      group: `${group}_exclude`,
      label: () => {
        const current = getMessages();
        return current.formatNone(names.join(current.orJoin));
      },
      descriptions: [extension ? m.extensionNone(text) : m.formatNone(text)],
      value: JSON.stringify([null, ...byCodeUnit(exclude)]),
    });
  }
  return chips;
}
function placeConditionLabel(place?: string | null): string | undefined {
  if (!place) return undefined;
  const m = getMessages();
  const label = areaLabel(place, m);
  return isAreaPreference(place) && label ? m.preferredPlace(label) : label;
}

export function conditionChips(
  conditions: Filters & { place?: string | null },
) {
  const m = getMessages();
  const chips: SearchConditionChip[] = [];
  const { time } = conditions;
  if (time) {
    const label = timeLabel(time);
    const open = time.start === null || time.end === null;
    const description =
      time.start === null && time.end === null
        ? m.anyCoverage
        : m.timeOverlap(label, open);
    chips.push({
      group: "time",
      label: () => timeLabel(time),
      descriptions: [description],
      value: JSON.stringify([
        timeBound(time.start, false),
        timeBound(time.end, true),
      ]),
    });
  }
  const place = conditions.place;
  if (place) {
    const label = placeConditionLabel(place);
    if (label)
      chips.push({
        group: "place",
        label: () => placeConditionLabel(place) ?? place,
        descriptions: [label],
        value: place,
      });
  }
  for (const group of ["formats", "extensions"] as const) {
    const filter = conditions[group];
    if (filter) chips.push(...fileChips(group, filter));
  }
  return [...chips, ...catalogChips(conditions)];
}

// Chip values and comparisons need the same order in every locale.
export function byCodeUnit(values: readonly string[]): string[] {
  return [...values].sort((a, b) => Number(a > b) - Number(a < b));
}

/** The requested values stay editable, but only the applied ones count. */
export function resultChips(
  result: TurnResult,
  ids?: ConditionEditor["ids"],
  state = result.state,
) {
  const search = result.search;
  const applied = search?.applied_conditions;
  const cards = search?.cards ?? [];
  const appliedChips = applied ? conditionChips(applied) : [];
  const committed = conditionChips(state).filter(({ group }) => ids?.[group]);
  const missing = unappliedChips(result);
  const visible = applied || missing.length ? appliedChips : committed;
  const chips = [...visible, ...missing].map((chip) => ({
    ...chip,
    id: committed.some(
      ({ group, value }) => group === chip.group && value === chip.value,
    )
      ? ids?.[chip.group]
      : undefined,
  }));
  return {
    chips: markInferredLanguages(chips, cards, applied?.language),
    appliedCount: appliedChips.length,
  };
}

export function missingConditions(
  state: SearchState,
  search?: TurnResult["search"],
) {
  if (!search?.warnings.includes("condition_filter_unavailable")) return [];
  const applied = search.applied_conditions;
  const checked = applied ? conditionChips(applied) : [];
  return conditionChips(search.parsed_conditions ?? state).filter(
    (chip) => !checked.some(({ group }) => group === chip.group),
  );
}

function unappliedChips(result: TurnResult) {
  return missingConditions(result.state, result.search).map((chip) => {
    const label = () => getMessages().filtersOmitted(chip.label());
    return { ...chip, label, descriptions: [label()] };
  });
}

function catalogChips(
  state: Pick<SearchState, CatalogField>,
): SearchConditionChip[] {
  return catalogFields.flatMap((field) =>
    (["include", "exclude"] as const).flatMap((side) => {
      const values = state[field]?.[side];
      if (!values?.length) return [];
      const label = () => {
        const m = getMessages();
        const name = m.catalogNames[field];
        const action = side === "include" ? name : m.excludeCatalog(name);
        const labels = values.map((value) => valueLabel(field, value));
        return `${action} ${labels.join(m.orJoin)}`;
      };
      return [
        {
          group: `${field}_${side}`,
          label,
          descriptions: [label()],
          value: JSON.stringify(byCodeUnit(values)),
        },
      ];
    }),
  );
}

function conditionName(field: ConditionField) {
  const m = getMessages();
  return field in m.catalogNames
    ? m.catalogNames[field as keyof typeof m.catalogNames]
    : m.conditionNames[field as keyof typeof m.conditionNames];
}

export function unknownFields(card: Card): ConditionField[] {
  return conditionFields.filter(
    (field) => card.condition_parts[field] === "unknown",
  );
}

// Name the conditions the metadata cannot yet confirm for this dataset.
export function unknownLabel(fields: ConditionField[]): string {
  const m = getMessages();
  const names = fields.map(conditionName);
  return names.length > 0 ? m.checkConditions(names) : m.someConditionsUnknown;
}

/** The years in file names that lie within the period of the filter. */
export function yearsInFilter(card: Card, applied: AppliedConditions) {
  const { start, end } = applied?.time ?? {};
  const first = Number(start?.slice(0, 4) ?? 0);
  const last = Number(end?.slice(0, 4) ?? 9999);
  const years = card.presentation?.filename_years ?? [];
  return years.filter((year) => first <= year && year <= last);
}

/** The years that only file names give, beside a period without them. */
function yearsOutsidePeriod(card: Card) {
  const years = card.presentation?.filename_years;
  const dated = card.temporal_coverage.status !== "absent";
  return dated && years?.length ? years : undefined;
}

function timeGap(card: Card): string {
  const m = getMessages();
  const { source, status } = card.temporal_coverage;
  const years = yearsOutsidePeriod(card);
  if (years) return m.yearsOutsidePeriod(years.map(String));
  return source === "title" ? m.timeTitleOnly : m.timeGaps[status];
}

// Why the metadata cannot confirm one condition: missing evidence, which
// is not evidence of a mismatch.
function gap(card: Card, field: ConditionField): string {
  const m = getMessages();
  if (field === "time") return timeGap(card);
  if (field === "place")
    return card.coverage_source === "text" ? m.placeFromText : m.placeMissing;
  if (field === "formats") return m.someFormatsMissing;
  if (field === "extensions") return m.someExtensionsMissing;
  return m.conditionMissing(conditionName(field));
}

export function gaps(cards: Card[]): string {
  const m = getMessages();
  const reasons = cards.flatMap((card) => {
    const fields = unknownFields(card);
    return fields.length > 0
      ? fields.map((field) => gap(card, field))
      : [m.incompleteMetadata];
  });
  return [...new Set(reasons)].join(m.listSeparator);
}

/** The same for one card, with the condition that the visitor set. */
export function gapSentence(
  card: Card,
  field: ConditionField,
  applied: AppliedConditions,
) {
  const m = getMessages();
  const reason = gap(card, field);
  if (field === "time" && yearsOutsidePeriod(card)) return reason;
  if (field === "time" && applied?.time)
    return reason + m.unknownTime(timeLabel(applied.time));
  const wanted = applied ? goal(field, applied) : "";
  return wanted ? reason + m.unknownWork(wanted) : reason;
}

// What one applied condition asks for, e.g. "涵蓋 2035 年".
export function goal(field: ConditionField, applied: SearchConditions): string {
  const m = getMessages();
  if (field === "time" && applied.time) {
    const label = timeLabel(applied.time);
    const open = applied.time.start === null || applied.time.end === null;
    return m.goalCoverage(label, open);
  }
  if (field === "formats" || field === "extensions") {
    const filter = applied[field];
    if (filter)
      return fileChips(field, filter)
        .flatMap((chip) => chip.descriptions)
        .join(m.listSeparator);
  }
  return "";
}

/** The same for a list, where the name of a place or a language is enough. */
export function wantedLabel(
  field: ConditionField,
  applied: SearchConditions,
): string {
  const wanted = goal(field, applied);
  if (wanted) return wanted;
  if (field === "place") return placeConditionLabel(applied.place) ?? "";
  return catalogChips(applied)
    .filter(({ group }) => group.startsWith(field + "_"))
    .map(({ label }) => label())
    .join(getMessages().listSeparator);
}

export function stateParts(state: Filters): string[] {
  const parts = state.time ? [timeLabel(state.time)] : [];
  for (const group of ["formats", "extensions"] as const) {
    const filter = state[group];
    if (filter)
      parts.push(
        fileChips(group, filter)
          .map((chip) => chip.label())
          .join(" · "),
      );
  }
  return [...parts, ...catalogChips(state).map(({ label }) => label())];
}

const MAX_NAMED_CONDITIONS = 4;

function conditionNames(
  conditions: ConditionSet,
  missing: SearchConditionChip[] = [],
  showBounds = false,
): string[] {
  const m = getMessages();
  const lunar = conditions.unapplied_time;
  return [
    ...conditionChips(conditions).map((chip) => {
      const omitted = missing.find(({ group }) => group === chip.group);
      const label = (omitted ?? chip).label();
      if (showBounds && chip.group === "place")
        return m.boxChange(label, boxCoordinates(chip.value, m));
      return label;
    }),
    ...(lunar ? [m.searchedAsText(lunar.text)] : []),
  ];
}

export function shortConditionList(names: string[]) {
  const m = getMessages();
  const label = names.slice(0, MAX_NAMED_CONDITIONS).join(m.listSeparator);
  const more = names.length - MAX_NAMED_CONDITIONS;
  return more > 0 ? m.andMore(label, more) : label;
}

export function hasChangedConditions(changes: TurnResult["changes"]) {
  return (
    !!changes &&
    [changes.added, changes.removed].some((conditions) =>
      Object.values(conditions).some(Boolean),
    )
  );
}

/** Say what a follow-up did to the conditions, also when it did nothing. */
export function conditionChanges(result: TurnResult): string {
  const { changes } = result;
  if (!changes) return "";
  const m = getMessages();
  const missing = unappliedChips(result);
  const replacedBox = [changes.added, changes.removed].every(({ place }) =>
    place?.startsWith("bbox:"),
  );
  const added = conditionNames(changes.added, missing, replacedBox);
  const removed = conditionNames(changes.removed, [], replacedBox);
  const kept = conditionNames(changes.kept, missing);
  // The condition row has every condition, except for the removed ones.
  if (!added.length && !removed.length) {
    // A newer site can have a condition that this page has no name for.
    return hasChangedConditions(changes)
      ? ""
      : m.conditionsUnchanged(shortConditionList(kept));
  }
  return [
    added.length ? m.conditionsAdded(shortConditionList(added)) : "",
    removed.length ? m.conditionsRemoved(removed.join(m.listSeparator)) : "",
    kept.length ? m.conditionsKept(shortConditionList(kept)) : "",
  ]
    .join("")
    .trim();
}
