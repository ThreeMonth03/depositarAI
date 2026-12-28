import type { Page } from "@playwright/test";

function luminance(color: string) {
  const [red, green, blue] = color.match(/\d+/g)!.map((channel) => {
    const srgb = Number(channel) / 255;
    return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
}

/** The contrast of two computed colors, as WCAG measures it. */
export function contrast(first: string, second: string) {
  const a = luminance(first);
  const b = luminance(second);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

/** The value of a color of palette.css in the current color scheme. */
export function paletteColor(page: Page, name: string) {
  return page.locator("body").evaluate((body, color) => {
    const swatch = body.appendChild(document.createElement("i"));
    swatch.style.color = `var(${color})`;
    const value = getComputedStyle(swatch).color;
    swatch.remove();
    return value;
  }, name);
}
