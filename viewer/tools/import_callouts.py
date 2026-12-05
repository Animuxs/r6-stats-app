"""Make viewer/maps/maps.json from the callout drill app's map data:

    python viewer/tools/import_callouts.py <the drill app's src folder>

It reads callouts.json (every map's floors and callouts, and where each callout is on the in-game
floor images) and maps/calibration.json (where replay positions land on those images), writes
maps.json, and copies the floor images of every calibrated map next to it. Maps without a
calibration are listed by name only: the viewer draws them on a plain grid.

Run it again after calibrating another map (tools/calibrate.py) or changing the callouts.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

MAPS = Path(__file__).resolve().parent.parent / "maps"

# the names r6-dissect gives each map (dissect/map_string.go), by the drill app's map id
PARSER_NAMES = {
    "bank": ["Bank", "BankY10"],
    "border": ["Border", "BorderY10"],
    "chalet": ["Chalet", "ChaletY10"],
    "clubhouse": ["ClubHouse", "ClubHouseY10"],
    "kafe": ["KafeDostoyevsky", "KafeDostoyevskyY10"],
    "lair": ["Lair", "LairY10"],
    "nighthaven": ["NighthavenLabs", "NighthavenLabsY10"],
    "villa": ["Villa", "VillaY10"],
    "fortress": ["Fortress", "FortressY10"],
}


def r4(v: float) -> float:
    return round(v, 4) + 0


def main(src: Path) -> None:
    drill = json.loads((src / "callouts.json").read_text(encoding="utf-8"))
    calibration = json.loads((MAPS / "calibration.json").read_text(encoding="utf-8"))["maps"]
    out = {"about": "Made by tools/import_callouts.py from the callout drill app's maps (callouts from "
                    f"{drill.get('source') or 'its call sheets'}) and calibration.json. Callout positions "
                    "and zones are fractions of the floor images' width and height.",
           "maps": []}
    for m in drill["maps"]:
        cal = calibration.get(m["id"])
        entry = {"id": m["id"], "name": m["name"], "aliases": PARSER_NAMES.get(m["id"], [m["name"]]),
                 "floors": []}
        out["maps"].append(entry)
        if not cal:
            continue
        floors = [f for f in m["floors"] if f.get("game")]
        if len(cal["cuts"]) != len(floors) - 1:
            sys.exit(f"{m['id']}: {len(floors)} floors need {len(floors) - 1} cuts, calibration.json has {len(cal['cuts'])}")
        if len(cal["floors"]) != len(floors):
            sys.exit(f"{m['id']}: {len(floors)} floors, calibration.json has {len(cal['floors'])}")
        entry.update(cuts=cal["cuts"], w=floors[0]["game"]["w"], h=floors[0]["game"]["h"])
        for f, world in zip(floors, cal["floors"]):
            if (f["game"]["w"], f["game"]["h"]) != (entry["w"], entry["h"]):
                sys.exit(f"{m['id']} {f['name']}: its floor images aren't all the same size")
            ax, bx, ay, by = f["fit"]  # call sheet -> in-game image
            image = Path(f["game"]["image"]).name
            shutil.copyfile(src / f["game"]["image"], MAPS / image)
            callouts = []
            for c in f["callouts"]:
                if c.get("gx") is None:
                    continue
                zone = [[[r4(ax * x + bx), r4(ay * y + by)] for x, y in ring] for ring in c.get("zone") or []]
                callouts.append({"name": c["name"], "x": c["gx"], "y": c["gy"], "zone": zone})
            entry["floors"].append({"name": f["name"], "image": image, "world": world, "callouts": callouts})
    (MAPS / "maps.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    done = [m["id"] for m in out["maps"] if m["floors"]]
    print(f"maps.json: {len(out['maps'])} maps, calibrated: {', '.join(done) or 'none'}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]))
