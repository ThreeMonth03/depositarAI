import { useSyncExternalStore } from "react";

import { inUnit } from "./duration";
import type { PublicSite } from "./generated/public-types";
import startSite from "./generated/site";
import type { Messages } from "./locale-zh-tw";
import zhTW from "./locale-zh-tw";

export type Locale = "zh-TW" | "en";
const storageKey = "depositar.locale";
const listeners = new Set<() => void>();
let englishCatalog: Promise<typeof zhTW> | undefined;
let locale: Locale = "zh-TW";
let catalog = zhTW;
type Text = { zh: string; en: string };
type PageSettings = Partial<PublicSite> & {
  examples?: Text[];
  help_lines?: { number: string; name: Text }[];
  map?: [number, number, number, number];
  logo?: string;
  description?: Text;
};
// The gateway supplies the catalog before any request to the website.
function readPage(): PageSettings {
  if (typeof document === "undefined") return {};
  const fields =
    document.querySelectorAll<HTMLMetaElement>('meta[name="site"]');
  const values = new Map(
    Array.from(fields, (field) => [field.dataset.key, field.content]),
  );
  if (!values.size) return {};
  const value = (key: string) => JSON.parse(values.get(key) ?? '""') as string;
  const text = (key: string) => ({
    zh: value(key + ".zh"),
    en: value(key + ".en"),
  });
  const lists = readLists(values, text, value);
  const description = values.has("description.en")
    ? text("description")
    : undefined;
  return {
    title: value("title"),
    address: value("address"),
    name: text("name"),
    logo: value("logo") || undefined,
    map: JSON.parse(values.get("map") ?? "null") as PageSettings["map"],
    description,
    ...lists,
  };
}

function readLists(
  values: Map<string | undefined, string>,
  text: (key: string) => Text,
  value: (key: string) => string,
) {
  const examples: Text[] = [];
  const help_lines: PageSettings["help_lines"] = [];
  for (let i = 0; values.has(`examples.${String(i)}.zh`); i++)
    examples.push(text(`examples.${String(i)}`));
  for (let i = 0; values.has(`help_lines.${String(i)}.number`); i++)
    help_lines.push({
      number: value(`help_lines.${String(i)}.number`),
      name: text(`help_lines.${String(i)}.name`),
    });
  return {
    examples: examples.length || values.has("examples") ? examples : undefined,
    help_lines:
      help_lines.length || values.has("help_lines") ? help_lines : undefined,
  };
}

const page = readPage();
let site = { ...startSite, ...page };
let messages: Messages;
let literalSearch = false;
show(locale, catalog);

function siteMessages(language: "en" | "zh") {
  const m = catalog(site.name[language], site.title);
  if (!literalSearch) return m;
  const { resumedSearch, siteDescription } = m.literal;
  return Object.assign(m, {
    resumedSearch,
    siteDescription,
  });
}

function show(next: Locale, texts: typeof zhTW) {
  locale = next;
  catalog = texts;
  const language = next === "en" ? "en" : "zh";
  messages = siteMessages(language);
  if (page.description) messages.siteDescription = page.description[language];
  if (page.examples || !usesTaiwan()) {
    messages.searchExamples = (page.examples ?? []).map(
      (item) => item[language],
    );
  }
  if (page.help_lines || !usesTaiwan()) {
    messages.helpLines = (page.help_lines ?? []).map(({ number, name }) => ({
      number,
      label: name[language],
    }));
    messages.helpElsewhere = messages.emergency;
    const { support } = messages;
    messages.distressMessage = support;
    messages.notices = { ...messages.notices, distress: () => support };
    messages.helpNote = messages.helpLines.length
      ? messages.helpLines
          .map(({ number, label }) => `${number} ${label}`)
          .join(" · ")
      : messages.emergency;
  }
}

export function loadEnglish() {
  englishCatalog ??= import("./locale-en")
    .then((module) => module.default)
    .catch((error) => {
      englishCatalog = undefined;
      throw error;
    });
  return englishCatalog;
}

export function getRequestedLocale(): Locale | undefined {
  const query = typeof location === "undefined" ? "" : location.search;
  const requested = new URLSearchParams(query).get("lang");
  return requested === "en" || requested === "zh-TW" ? requested : undefined;
}

function preferredLocale(): Locale {
  const requested = getRequestedLocale();
  if (requested) return requested;
  try {
    const stored = localStorage.getItem(storageKey);
    if (stored === "en" || stored === "zh-TW") return stored;
  } catch {
    // Storage can be blocked by the browser.
  }
  const language = typeof navigator === "undefined" ? "" : navigator.language;
  return /^zh(?:-|$)/i.test(language) ? "zh-TW" : "en";
}

if (preferredLocale() === "en") {
  try {
    show("en", await loadEnglish());
  } catch {
    // Fall back to the bundled catalog if the English chunk is unavailable.
  }
}

export function getLocale() {
  return locale;
}

export function getMessages() {
  return messages;
}

export function usesTaiwan() {
  return site.address === startSite.address;
}

export function examplesFor(m: Messages, literal?: boolean) {
  return literal && !page.examples && usesTaiwan()
    ? m.literal.examples
    : m.searchExamples;
}

export function initialMap() {
  return page.map;
}

export function getLogo() {
  return page.logo;
}

export function getSiteAddress() {
  return site.address;
}

/** Take over the site that the website names if it isn't our own. */
export function setSite(next?: PublicSite, literal = false) {
  if (!next && literal === literalSearch) return;
  literalSearch = literal;
  if (next) site = { ...startSite, ...next };
  show(locale, catalog);
  for (const listener of listeners) listener();
}

export function subscribeLocale(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export async function setLocale(next: Locale) {
  if (locale === next) return;
  show(next, next === "en" ? await loadEnglish() : zhTW);
  try {
    localStorage.setItem(storageKey, next);
  } catch {
    // Keep the choice in memory for this visit.
  }
  try {
    const url = new URL(location.href);
    if (url.searchParams.has("lang")) {
      url.searchParams.set("lang", next);
      history.replaceState(history.state, "", url);
    }
  } catch {
    // A blocked history update must not prevent changing the language.
  }
  listeners.forEach((listener) => listener());
}

export function useLocale() {
  return useSyncExternalStore(subscribeLocale, getLocale);
}

export function useMessages() {
  return useSyncExternalStore(subscribeLocale, getMessages);
}

export type LocalizedText =
  string | ((messages: Messages, locale: Locale) => string);

export function localize(
  text: LocalizedText,
  currentMessages = getMessages(),
  currentLocale = getLocale(),
): string {
  return typeof text === "string" ? text : text(currentMessages, currentLocale);
}

/** Only English has a space between two sentences. */
export function joinSentences(...sentences: (string | undefined)[]) {
  return sentences.filter(Boolean).join(getLocale() === "en" ? " " : "");
}

/** A sentence, with the space that it needs after another one. */
export function sentenceAfter(said: string, added = "") {
  return joinSentences(said, added).slice(said.length);
}

export function traceRetentionPeriod(
  numberLocale: string,
  days: number,
): string {
  const seconds = Math.round(days * 86400);
  const units = [
    ["day", 86400],
    ["hour", 3600],
    ["minute", 60],
    ["second", 1],
  ] as const;
  const [unit, length] =
    units.find(([, size]) => seconds % size === 0) ?? units[3];
  return inUnit(numberLocale, seconds / length, unit);
}
