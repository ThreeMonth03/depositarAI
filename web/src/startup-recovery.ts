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
  const chinese = /^zh(?:-|$)/i.test(language);
  document.documentElement.lang = chinese ? "zh-TW" : "en";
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

function showNotice() {
  const { classList } = document.documentElement;
  classList.add("start-failed");
  classList.toggle("start-unstyled", unstyled);
}

function handleMissingFile() {
  if (reloading) return;
  if (isBroken() && mayReload()) {
    reloading = true;
    // Other visitors may have the same problem, so spread the second tries.
    setTimeout(
      () => {
        reloading = false;
        // The program can do without some files, for example the English texts.
        if (!isBroken()) return;
        const box =
          document.querySelector<HTMLTextAreaElement>(".composer textarea");
        if (box?.value || document.querySelector(".search-progress"))
          showNotice();
        else location.reload();
      },
      1000 + Math.random() * 2000,
    );
  } else showNotice();
}

showOneLanguage();
addEventListener(
  "error",
  ({ target }) => {
    const style =
      target instanceof HTMLLinkElement && target.rel === "stylesheet";
    // The style sheet of the page stands in the body. Those of a part that
    // loads later go into the head.
    if (style && document.body.contains(target)) unstyled = true;
    if (style || target instanceof HTMLScriptElement) handleMissingFile();
  },
  true,
);
// Vite sends this event if a part that loads later is missing.
addEventListener("vite:preloadError", handleMissingFile);
