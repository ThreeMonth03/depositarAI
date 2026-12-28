"""Verify WCAG 2.x contrast for the web palette in both color schemes."""

import re
from pathlib import Path

STYLESHEETS = (Path("web/src/styles/palette.css"), Path("web/src/map.css"))
SCHEMES = ("light", "dark")
TEXT = 4.5
UI = 3.0
PAIRS = (
    ("ink", "canvas", TEXT, "Body and header text"),
    ("ink", "surface", TEXT, "Card, composer and editor text"),
    ("ink", "tint", TEXT, "Query bubble and overview text"),
    ("ink", "subtle", TEXT, "Info notice and diagnostics"),
    ("ink", "home-glow", TEXT, "Home subtitle and header text"),
    ("muted", "canvas", TEXT, "Counts and condition join words"),
    ("muted", "surface", TEXT, "Card byline, placeholder and attribution"),
    ("muted", "tint", TEXT, "Query label, feedback and disabled buttons"),
    ("muted", "subtle", TEXT, "Dataset chips"),
    ("accent", "canvas", TEXT, "Turn heading and page links"),
    ("accent", "surface", TEXT, "Card, file and map attribution links"),
    ("accent", "tint", TEXT, "Condition labels and selected feedback"),
    ("accent", "home-glow", TEXT, "Home wordmark accent"),
    ("on-action", "action", TEXT, "Primary button labels"),
    ("on-action", "action-hover", TEXT, "Hovered and pressed primary labels"),
    (
        "warning-ink",
        "warning-bg",
        TEXT,
        "Possible match and place-exclusion labels",
    ),
    ("warning-ink", "surface", TEXT, "Unconfirmed condition note"),
    ("error-ink", "error-bg", TEXT, "Error notice"),
    ("error-ink", "surface", TEXT, "Trace, export and map errors"),
    ("line-strong", "surface", UI, "Input, feedback and zoom borders"),
    ("line-strong", "canvas", UI, "Header and filter borders"),
    ("line-strong", "home-glow", UI, "Home header and example borders"),
    ("line-strong", "tint", UI, "Feedback, toggle and citation borders"),
    ("accent", "canvas", UI, "Focus ring and expanded filter indicator"),
    ("accent", "surface", UI, "Focus ring and pressed map mode indicator"),
    ("accent", "tint", UI, "Focus ring and inset state indicators"),
    ("accent", "home-glow", UI, "Focus ring and expanded consent indicator"),
    ("action", "canvas", UI, "Primary button shape"),
    ("action", "surface", UI, "Send and Apply button shape"),
    ("error-ink", "surface", UI, "Invalid coordinate control border"),
    ("unconfirmed", "canvas", UI, "Marks of what the site found by itself"),
    ("unconfirmed", "surface", UI, "The same marks beside the score"),
    ("map-line", "map-land", UI, "Map boundaries on land"),
    ("map-line", "map-water", UI, "Map coastline against water"),
    ("map-selection", "map-land", UI, "Selection outline on land"),
    ("map-selection", "map-water", UI, "Selection outline on water"),
    ("line-strong", "map-land", UI, "Zoom border against land"),
    ("line-strong", "map-water", UI, "Zoom border against water"),
)

# The palette is in top-level :root blocks with overrides in a dark
# prefers-color-scheme media block. Local component variables are excluded.
_ROOT = re.compile(
    r"(?m)^:root\s*\{(?P<light>[^{}]*)\}"
    r"|^@media\s*\(\s*prefers-color-scheme\s*:\s*dark\s*\)\s*\{"
    r"\s*:root\s*\{(?P<dark>[^{}]*)\}"
)
_TOKEN = re.compile(r"--([-\w]+)\s*:\s*([^;]+);")
_ALIAS = re.compile(r"var\(\s*--([-\w]+)\s*\)")
_HEX = re.compile(r"#(?:[0-9a-f]{3}|[0-9a-f]{6})", re.IGNORECASE)


def palette(paths):
    """Load root tokens, with dark declarations overriding the defaults."""
    light, dark = {}, {}
    for path in paths:
        source = re.sub(r"/\*.*?\*/", "", path.read_text(), flags=re.DOTALL)
        for rule in _ROOT.finditer(source):
            light.update(_TOKEN.findall(rule["light"] or ""))
            dark.update(_TOKEN.findall(rule["dark"] or ""))
    return {"light": light, "dark": light | dark}


def resolve(tokens, name):
    """Resolve a hex color or a chain of custom property references."""
    visited = set()
    while name not in visited:
        visited.add(name)
        if name not in tokens:
            raise ValueError(f"missing token --{name}")
        value = tokens[name].strip()
        alias = _ALIAS.fullmatch(value)
        if not alias:
            if not _HEX.fullmatch(value):
                raise ValueError(f"--{name} is not an opaque hex color")
            return value[1:]
        name = alias[1]
    raise ValueError(f"cyclic reference to --{name}")


def _linear_srgb(value):
    if value <= 0.04045:
        return value / 12.92
    return ((value + 0.055) / 1.055) ** 2.4


def luminance(color):
    if len(color) == 3:
        color = "".join(component * 2 for component in color)
    return sum(
        weight * _linear_srgb(int(color[index : index + 2], 16) / 255)
        for index, weight in zip((0, 2, 4), (0.2126, 0.7152, 0.0722))
    )


def _ratio(tokens, pair):
    foreground, background, _, _ = pair
    dark, light = sorted(
        luminance(resolve(tokens, name)) for name in (foreground, background)
    )
    return (light + 0.05) / (dark + 0.05)


def _check_scheme(scheme, tokens):
    passed = 0
    for pair in PAIRS:
        foreground, background, minimum, use = pair
        label = f"{scheme} --{foreground} / --{background} ({use})"
        try:
            ratio = _ratio(tokens, pair)
        except ValueError as error:
            print(f"FAIL {label}: {error}")
            continue
        ok = ratio >= minimum
        passed += ok
        status, operator = ("PASS", "≥") if ok else ("FAIL", "<")
        print(f"{status} {label}: {ratio:.2f}:1 {operator} {minimum:g}:1")
    print(f"{scheme}: {passed}/{len(PAIRS)} contrast pairs passed")
    return passed == len(PAIRS)


def main(paths=STYLESHEETS):
    tokens = palette(paths)
    results = [_check_scheme(scheme, tokens[scheme]) for scheme in SCHEMES]
    return int(not all(results))


if __name__ == "__main__":
    raise SystemExit(main())
