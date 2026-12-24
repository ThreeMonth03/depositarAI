"""Render the checked-in social card with librsvg and DejaVu Sans."""

import argparse
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

WEB = Path("web")
SVG_NAMESPACE = "http://www.w3.org/2000/svg"


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    ET.register_namespace("", SVG_NAMESPACE)
    mark = ET.parse(WEB / "src/assets/search-symbol.svg").getroot()
    mark.attrib.update(x="504", y="130", width="192", height="192")
    card = ET.fromstring(f"""<svg xmlns="{SVG_NAMESPACE}"
        width="1200" height="630" viewBox="0 0 1200 630">
      <rect width="1200" height="630" fill="#e6fbf2"/>
      <rect x="48" y="48" width="1104" height="534" rx="44" fill="#fff"/>
      <text x="600" y="421" text-anchor="middle" fill="#173b35"
        font-family="DejaVu Sans" font-size="86"
        font-weight="bold">depositar AI</text>
      <rect x="548" y="465" width="104" height="8" rx="4" fill="#00e09b"/>
    </svg>""")
    card.append(mark)
    subprocess.run(
        ["rsvg-convert", "--output", str(WEB / "public/social-preview.png")],
        input=ET.tostring(card),
        check=True,
    )


if __name__ == "__main__":
    main()
