"""Geometry and XML validity regression tests for Volt brand SVG assets."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

ASSETS_DIR = Path(__file__).resolve().parents[2] / "docs" / "assets"
SVG_NS = "{http://www.w3.org/2000/svg}"


def _estimate_text_span(elem: ET.Element) -> tuple[float, float]:
    content = "".join(elem.itertext()).strip()
    font_size = float(elem.attrib.get("font-size", "12"))
    letter_spacing = float(elem.attrib.get("letter-spacing", "0"))
    est_width = len(content) * (0.65 * font_size + letter_spacing)
    x = float(elem.attrib["x"])
    anchor = elem.attrib.get("text-anchor", "start")
    if anchor == "middle":
        return (x - est_width / 2.0, x + est_width / 2.0)
    if anchor == "end":
        return (x - est_width, x)
    return (x, x + est_width)


def test_all_svg_assets_valid_xml_and_text_fits_containers():
    svg_files = sorted(ASSETS_DIR.glob("*.svg"))
    assert len(svg_files) >= 5

    for svg_path in svg_files:
        root = ET.parse(svg_path).getroot()
        _, _, vb_w, vb_h = (float(v) for v in root.attrib["viewBox"].split())
        assert vb_w > 0 and vb_h > 0

        rects = [
            (
                float(r.attrib.get("x", 0)),
                float(r.attrib.get("y", 0)),
                float(r.attrib["width"]),
                float(r.attrib["height"]),
            )
            for r in root.iter(f"{SVG_NS}rect")
            if "width" in r.attrib and "height" in r.attrib
        ]

        for text_el in root.iter(f"{SVG_NS}text"):
            x0, x1 = _estimate_text_span(text_el)
            y = float(text_el.attrib["y"])
            assert 0 <= x0 and x1 <= vb_w, f"{svg_path.name}: text '{text_el.text}' escapes canvas ({x0:.1f}..{x1:.1f})"

            enclosing = [
                (rx, ry, rw, rh)
                for rx, ry, rw, rh in rects
                if rw < vb_w * 0.6 and rx <= (x0 + x1) / 2 <= rx + rw and ry <= y <= ry + rh
            ]
            for rx, _, rw, _ in enclosing:
                assert x0 >= rx + 8.0 and x1 <= rx + rw - 8.0, (
                    f"{svg_path.name}: text '{text_el.text}' overflows box [{rx}, {rx + rw}] ({x0:.1f}..{x1:.1f})"
                )

            if "banner" in svg_path.name and float(text_el.attrib["x"]) < 900:
                assert x1 <= 940.0, f"{svg_path.name}: banner text '{text_el.text}' encroaches right panel ({x1:.1f})"
