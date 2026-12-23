# Website branding and assets

The website pairs the **depositar AI** wordmark with a document and magnifying
glass icon drawn for this project. “探索 depositar” (Explore depositar) opens
the public depositar data site. The icon identifies this project independently.

## Visual rules

- Light and dark themes follow the system setting. The home page uses a pale
  green glow. Dataset links use bold type in the brand color and show an
  underline on hover.
- The home page places the full icon, product name, and a one-line description
  above the search box. Once a conversation starts, the header shows a smaller
  version of the full icon and the product name. “使用說明” (Help) and “新搜尋”
  (New search) remain visible on mobile.
- The favicon uses the same document and magnifying glass.
- The home link uses the accessible name “depositar AI 首頁” (depositar AI home).
  Decorative images use empty alt text to avoid duplicate announcements.

## Assets and packaging

`web/src/assets/search-symbol.svg` supplies the icon for the home page,
conversation header, and browser tab. The product name uses HTML text and
system fonts.

Vite builds the assets into same-origin static files with hashed filenames.
Keep the assets free of scripts, external references, and event handlers,
and keep the existing CSP restrictions. Browser tests cover same-origin
loading, the SVG MIME type, light and dark contrast, and the mobile layout.
See the [interaction design](SEARCH_WEBSITE_UX.md).
