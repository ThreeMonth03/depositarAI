// The page runs this file before the program, as a plain script. It has no
// imports, so it also works when the program can't load.
export {};

const reloadKey = "depositar.page-reload";
const reloadPauseMs = 60_000;
let reloading = false;
let unstyled = false;

function showOneLanguage() {
  let language = new URLSearchParams(location.search).get("lang");
  try {
    language ??= localStorage.getItem("depositar.locale");
  } catch {
    // Storage can be blocked by the browser.
  }
  language ??= navigator.language;
  if (/^zh(?:-|$)/i.test(language)) document.documentElement.lang = "zh-TW";
  if (/^en(?:-|$)/i.test(language)) document.documentElement.lang = "en";
  document.documentElement.classList.add("start-script");
}

function mayReload() {
  try {
    const last = Number(sessionStorage.getItem(reloadKey));
    if (Date.now() - last < reloadPauseMs) return false;
    sessionStorage.setItem(reloadKey, String(Date.now()));
    return true;
  } catch {
    // Without storage, nothing would stop the page from reloading forever.
    return false;
  }
}

const isBroken = () =>
  unstyled || !document.getElementById("root")?.hasChildNodes();

function handleMissingFile() {
  if (reloading) return;
  if (isBroken() && mayReload()) {
    reloading = true;
    // Other visitors may have the same problem, so spread the second tries.
    setTimeout(
      () => {
        reloading = false;
        // The program can do without some files, for example the English texts.
        if (isBroken()) location.reload();
      },
      1000 + Math.random() * 2000,
    );
  } else {
    // index.html shows its notice if the page has no style, or is empty.
    const { classList } = document.documentElement;
    classList.add("start-failed");
    classList.toggle("start-unstyled", unstyled);
  }
}

showOneLanguage();
addEventListener(
  "error",
  ({ target }) => {
    const style =
      target instanceof HTMLLinkElement && target.rel === "stylesheet";
    // The first style sheet is that of the page. Later ones belong to one part.
    if (style && target === document.querySelector("link[rel=stylesheet]"))
      unstyled = true;
    if (style || target instanceof HTMLScriptElement) handleMissingFile();
  },
  true,
);
// Vite sends this event if a part that loads later is missing.
addEventListener("vite:preloadError", handleMissingFile);
