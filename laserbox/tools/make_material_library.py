#!/usr/bin/env python3
"""Write the stock Laserbox presets as a LightBurn library and as JSON.

The numbers come from the vendor app, not from cuts made here. They are starting
points for a test piece. LightBurn: Library window, Load, pick the .clb file.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import xml.etree.ElementTree as ET

SOURCE = "Laserbox 1.1.9 app, src/browser/domain/material/MaterialListData.js"
SOURCE_SHA256 = "f2cc7db3ea96137bd573ef1c2f40e0d018d94fefaee7b2de911e8f24af9cd6d2"
ROOT = Path(__file__).resolve().parents[1]

# Stock id, material, thickness mm, cut (power %, mm/s), engrave (power %, mm/s).
# Every stock preset uses one pass. Left out: entries for the Mini machine, and
# nine phone models that have no thickness.
STOCK = (
    (0, "Basswood", 3, (95, 20), (40, 80)),
    (1, "Basswood", 5, (100, 7), (40, 80)),
    (62, "Basswood", 2.5, (90, 20), (30, 80)),
    (63, "Basswood", 1.8, (90, 20), (30, 80)),
    (61, "MDF", 3, (90, 20), (30, 80)),
    (16, "Acrylic", 3, (100, 7), (50, 80)),
    (17, "Acrylic", 5, (100, 4), (50, 80)),
    (60, "Acrylic", 2.5, (90, 4), (35, 80)),
    (2, "Black walnut", 3, (95, 12), (50, 80)),
    (3, "Black walnut", 5, (100, 12), (50, 80)),
    (6, "Pine plywood", 3, (95, 13), (50, 80)),
    (7, "Pine plywood", 5, (95, 13), (50, 80)),
    (10, "Cherry plywood", 3, (95, 14), (50, 80)),
    (11, "Cherry plywood", 5, (100, 11), (50, 80)),
    (12, "Mahogany", 3, (95, 15), (50, 80)),
    (13, "Mahogany", 5, (100, 6), (50, 80)),
    (14, "Willow", 3, (95, 12), (50, 80)),
    (15, "Willow", 5, (100, 5), (50, 80)),
    (27, "Cardboard", 2, (90, 40), (35, 100)),
    (28, "Cardboard", 3.5, (100, 27), (35, 100)),
    (100, "Paper", 0, (25, 100), (25, 100)),
)


def presets():
    """One flat record per material, thickness and operation."""
    return [{
        "id": f"stock-{number}-{operation}",
        "material": material,
        "thickness_mm": thickness,
        "operation": operation,
        "power_percent": power,
        "speed_mm_s": speed,
        "passes": 1,
        "source": f"{SOURCE}, id {number}",
    } for number, material, thickness, cut, engrave in STOCK
        for operation, (power, speed) in (("cut", cut), ("engrave", engrave))]


def json_text(records):
    return json.dumps({
        "version": 1,
        "note": "Starting points from the vendor app. Not tested on this machine. Test on scrap first.",
        "source_sha256": SOURCE_SHA256,
        "presets": records,
    }, indent=2) + "\n"


def clb_text(records):
    """The element names were checked against two public .clb files (see jobs.md)."""
    library = ET.Element("LightBurnLibrary")
    folders = {}
    for record in sorted(records, key=lambda r: (r["material"], r["thickness_mm"], r["operation"])):
        name = record["material"]
        if name not in folders:
            folders[name] = ET.SubElement(library, "Material", name=name)
        cut = record["operation"] == "cut"
        words = f"{'Cut' if cut else 'Engrave'}, stock app starting point"
        if record["thickness_mm"]:
            title = f"{record['thickness_mm']:.4f}"
            entry = ET.SubElement(folders[name], "Entry", Thickness=title, Desc=words)
        else:
            title = "Sheet"
            entry = ET.SubElement(folders[name], "Entry", Thickness="-1.0000", Desc=words,
                                  NoThickTitle=title)
        setting = ET.SubElement(entry, "CutSetting", type="Cut" if cut else "Scan")
        power = f"{record['power_percent']:g}"
        values = [("index", 0), ("name", ""), ("LinkPath", f"{name}/{title}/{words}"),
                  ("minPower", power), ("maxPower", power), ("speed", f"{record['speed_mm_s']:g}"),
                  ("priority", 0), ("runBlower", 1), ("numPasses", record["passes"])]
        if not cut:
            values += [("bidir", 1), ("overscan", 1), ("overscanPercent", 2.5),
                       ("interval", 0.1), ("angle", 0)]
        for tag, value in values:
            ET.SubElement(setting, tag, Value=str(value))
    ET.indent(library, "    ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(library, encoding="unicode") + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--folder", type=Path, default=ROOT / "data")
    folder = parser.parse_args(argv).folder
    records = presets()
    for name, text in (("Laserbox-materials.clb", clb_text(records)),
                       ("Laserbox-materials.json", json_text(records))):
        (folder / name).write_text(text, encoding="utf-8")
        print(f"{folder / name}: {len(records)} presets")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
