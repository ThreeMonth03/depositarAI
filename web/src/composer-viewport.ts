/** Keep the focused search box above the keyboard when only the visible
 * part of the page shrinks. A zoomed page should still pan normally. */
export function followVisualViewport(box: HTMLElement) {
  const viewport = window.visualViewport;
  if (!viewport) return undefined;

  const update = () => {
    const { height, offsetTop, scale } = viewport;
    const inset =
      scale === 1 && height > 0
        ? Math.max(0, window.innerHeight - height - offsetTop)
        : 0;
    box.style.setProperty("--keyboard-inset", `${String(inset)}px`);
  };

  update();
  window.addEventListener("resize", update);
  viewport.addEventListener("resize", update);
  viewport.addEventListener("scroll", update);
  return () => {
    window.removeEventListener("resize", update);
    viewport.removeEventListener("resize", update);
    viewport.removeEventListener("scroll", update);
    box.style.removeProperty("--keyboard-inset");
  };
}
