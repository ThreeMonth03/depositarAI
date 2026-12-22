import { useSyncExternalStore } from "react";

import type { Messages } from "./locale-zh-tw";
import zhTW from "./locale-zh-tw";

export type Locale = "zh-TW" | "en";
const storageKey = "depositar.locale";
const listeners = new Set<() => void>();
let englishCatalog: Promise<Messages> | undefined;
let locale: Locale = "zh-TW";
let messages = zhTW;

function loadEnglish() {
  englishCatalog ??= import("./locale-en")
    .then((module) => module.default)
    .catch((error) => {
      englishCatalog = undefined;
      throw error;
    });
  return englishCatalog;
}

export function getRequestedLocale(): Locale | undefined {
  const requested = new URLSearchParams(globalThis.location?.search).get(
    "lang",
  );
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
  const language = globalThis.navigator?.language;
  return !language || /^zh(?:-|$)/i.test(language) ? "zh-TW" : "en";
}

if (preferredLocale() === "en") {
  try {
    messages = await loadEnglish();
    locale = "en";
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

export function subscribeLocale(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export async function setLocale(next: Locale) {
  if (locale === next) return;
  messages = next === "en" ? await loadEnglish() : zhTW;
  locale = next;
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
  return new Intl.NumberFormat(numberLocale, {
    style: "unit",
    unit,
    unitDisplay: "long",
  }).format(seconds / length);
}
