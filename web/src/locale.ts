import { useSyncExternalStore } from "react";
import zhTW from "./locale-zh-tw";
import type { Messages } from "./locale-zh-tw";

type Locale = "zh-TW" | "en";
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

// Keep the partial English catalog behind an explicit fixture opt-in.
if (new URLSearchParams(globalThis.location?.search).get("lang") === "en") {
  try {
    // Resolve the initial language before the first React render.
    await setLocale("en");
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

async function setLocale(next: Locale) {
  if (locale === next) return;
  messages = next === "en" ? await loadEnglish() : zhTW;
  locale = next;
  listeners.forEach((listener) => listener());
}

export function useLocale() {
  return useSyncExternalStore(subscribeLocale, getLocale);
}

export function useMessages() {
  return useSyncExternalStore(subscribeLocale, getMessages);
}
