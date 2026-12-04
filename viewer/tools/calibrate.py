"""Work out where replay positions land on a map's floor images, for maps/calibration.json:

    python viewer/tools/calibrate.py <map id> <match.json> [more.json ...] [--cuts -2.2,2.4] [--preview <folder>] [--write]

The .json files are r6-dissect output with positions (r6-dissect <match folder> --positions -o match.json),
from matches on that map; one match of 5 or more rounds is plenty. It needs numpy, scipy and Pillow.

Every position a player stood at is open floor, so the fit slides, turns and scales the positions over
the floor images until as many as possible land on floor and as few as possible on walls (the white
lines of the in-game images). Floors are told apart by height: --cuts gives the heights between one
floor and the next, bottom first; without it they're guessed from where players stood.

--preview draws the positions on each floor image as fitted, to check by eye. --write saves the fit to
calibration.json; run tools/import_callouts.py afterwards to update maps.json and copy the images.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import signal

HERE = Path(__file__).resolve().parent
MAPS = HERE.parent / "maps"
WALL = 225     # a pixel whose red, green and blue are all above this is a wall
PENALTY = 2.0  # a position on a wall costs this many positions on floor
OFF_IMAGE = -0.25

# the 8 ways the image can be turned or mirrored against the map's axes: (u, v) from (x, y)
TURNS = [((1, 0), (0, -1)), ((0, -1), (-1, 0)), ((-1, 0), (0, 1)), ((0, 1), (1, 0)),
         ((1, 0), (0, 1)), ((0, 1), (-1, 0)), ((-1, 0), (0, -1)), ((0, -1), (1, 0))]


def floor_images(map_id: str, drill_src: Path | None) -> list[Path]:
    """The map's floor images, bottom first: from maps.json, else the drill app's folder."""
    maps = json.loads((MAPS / "maps.json").read_text(encoding="utf-8"))["maps"]
    entry = next((m for m in maps if m["id"] == map_id), None)
    if entry is None:
        sys.exit(f"no map {map_id!r} in maps.json")
    if entry["floors"]:
        return [MAPS / f["image"] for f in entry["floors"]]
    if not drill_src:
        sys.exit(f"{map_id} isn't calibrated yet, so its images aren't here: pass --drill <the drill app's src folder>")
    drill = json.loads((drill_src / "callouts.json").read_text(encoding="utf-8"))["maps"]
    floors = next(m for m in drill if m["id"] == map_id)["floors"]
    return [drill_src / f["game"]["image"] for f in floors if f.get("game")]


def positions(files: list[str]) -> np.ndarray:
    """Every sample of every player in the files: rows of x, y, z."""
    rows = []
    for name in files:
        data = json.loads(Path(name).read_text(encoding="utf-8"))
        for rnd in data.get("rounds") or [data]:
            for player in (rnd.get("positions") or {}).get("players", []):
                if player["samples"]:
                    rows.append(np.array(player["samples"])[:, 1:4])
    if not rows:
        sys.exit("no positions in those files: make them with r6-dissect's --positions, from Y11 replays")
    return np.concatenate(rows)


def guess_cuts(z: np.ndarray, floors: int) -> list[float]:
    """Heights between floors: 1-D k-means on where players stood, then the midpoints."""
    centers = np.quantile(z, np.linspace(0.1, 0.9, floors))
    for _ in range(50):
        label = np.abs(z[:, None] - centers[None]).argmin(1)
        centers = np.array([z[label == k].mean() if (label == k).any() else centers[k] for k in range(floors)])
    centers.sort()
    return [round(float(a + b) / 2, 1) for a, b in zip(centers, centers[1:])]


def pool(wall: np.ndarray, ds: int) -> np.ndarray:
    if ds == 1:
        return wall
    h, w = wall.shape[0] // ds, wall.shape[1] // ds
    return wall[:h * ds, :w * ds].reshape(h, ds, w, ds).max(axis=(1, 3))


def search(points: list[np.ndarray], walls: list[np.ndarray], ds: int, scales, turns, keep: int = 5):
    """The best (score, turn, scale, tx, ty) at image size / ds; tx, ty in full-size pixels."""
    scores = [np.where(pool(w, ds), -PENALTY, 1.0) for w in walls]
    found = []
    for t in turns:
        (a, b), (d, e) = TURNS[t]
        for s in scales:
            uv = [np.stack([a * p[:, 0] + b * p[:, 1], d * p[:, 0] + e * p[:, 1]], 1) * s / ds for p in points]
            every = np.concatenate([q for q in uv if len(q)])
            lo, hi = np.floor(every.min(0)), every.max(0)
            gw, gh = int(hi[0] - lo[0]) + 2, int(hi[1] - lo[1]) + 2
            total = None
            for q, score in zip(uv, scores):
                grid = np.zeros((gh, gw))
                if len(q):
                    k = (q - lo).astype(int)
                    grid[k[:, 1], k[:, 0]] = 1  # where players went, not how long they stayed
                padded = np.pad(score, ((gh, gh), (gw, gw)), constant_values=OFF_IMAGE)
                c = signal.fftconvolve(padded, grid[::-1, ::-1], mode="valid")
                total = c if total is None else total + c
            i = np.unravel_index(np.argmax(total), total.shape)
            found.append((float(total[i]), t, float(s), float((i[1] - gw - lo[0]) * ds), float((i[0] - gh - lo[1]) * ds)))
    found.sort(reverse=True)
    return found[:keep]


def preview(points: list[np.ndarray], images: list[Path], world: list[float], folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    a, b, c, d, e, f = world
    for p, image in zip(points, images):
        im = Image.open(image).convert("RGB")
        draw = ImageDraw.Draw(im)
        for x, y in p:
            u, v = a * x + b * y + c, d * x + e * y + f
            draw.ellipse((u - 1.5, v - 1.5, u + 1.5, v + 1.5), fill=(255, 60, 40))
        im.save(folder / (image.stem + "_fit.png"))
        print("drew", folder / (image.stem + "_fit.png"))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("map")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--cuts", help="heights between floors, bottom first, e.g. -2.2,2.4")
    ap.add_argument("--drill", type=Path, help="the drill app's src folder, for a map not calibrated yet")
    ap.add_argument("--preview", type=Path, help="a folder to draw the fitted positions in")
    ap.add_argument("--write", action="store_true", help="save the fit to maps/calibration.json")
    args = ap.parse_args()

    images = floor_images(args.map, args.drill)
    xyz = positions(args.files)
    cuts = [float(v) for v in args.cuts.split(",")] if args.cuts else guess_cuts(xyz[:, 2], len(images))
    if len(cuts) != len(images) - 1:
        sys.exit(f"{len(images)} floors need {len(images) - 1} cuts")
    print(f"{len(xyz)} positions; floors cut at heights {cuts}")
    level = np.digitize(xyz[:, 2], cuts)
    points = [xyz[level == k][:, :2] for k in range(len(images))]
    for image, p in zip(images, points):
        print(f"  {image.stem}: {len(p)} positions")
    walls = [np.asarray(Image.open(i).convert("RGB")).min(axis=2) > WALL for i in images]

    started = time.time()
    coarse = search(points, walls, 2, np.arange(6, 16.01, 0.25), range(len(TURNS)))
    for r in coarse:
        print("  coarse: score %.0f, turn %d, %.2f px/m, at (%.0f, %.0f)" % r)
    best = coarse[0]
    fine = search(points, walls, 1, np.arange(best[2] - 0.4, best[2] + 0.41, 0.05), [best[1]], keep=1)[0]
    score, turn, s, tx, ty = fine
    (a, b), (d, e) = TURNS[turn]
    world = [round(a * s, 3) + 0, round(b * s, 3) + 0, round(tx, 1), round(d * s, 3) + 0, round(e * s, 3) + 0, round(ty, 1)]
    print(f"fit in {time.time() - started:.0f}s: score {score:.0f}, world {world}")

    if args.preview:
        preview(points, images, world, args.preview)
    if args.write:
        path = MAPS / "calibration.json"
        cal = json.loads(path.read_text(encoding="utf-8"))
        cal["maps"][args.map] = {"world": world, "cuts": cuts, "from": f"{len(args.files)} file(s), {len(xyz)} positions"}
        path.write_text(json.dumps(cal, indent=2) + "\n", encoding="utf-8")
        print("saved to", path, "- now run tools/import_callouts.py")


if __name__ == "__main__":
    main()
