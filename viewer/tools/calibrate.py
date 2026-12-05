"""Work out where replay positions land on a map's floor images, for maps/calibration.json:

    python viewer/tools/calibrate.py <map id> <match.json> [more.json ...] [--cuts -2.2,2.4] [--preview <folder>] [--write]

The .json files are r6-dissect output with positions (r6-dissect <match folder> --positions -o match.json),
from matches on that map. One match is enough when its rounds use every floor; more matches fit better.
It needs numpy, scipy and Pillow, and takes a few minutes.

Nobody stands inside a wall (the white lines of the in-game images). So the fit first finds where the gaps
between the places defenders stood match the walls, for the whole map at once. The images are drawn from
a camera high above, so each floor up is a little larger and further over. The last step fits that camera:
every floor gets its own place, and none can drift off on its own.

Floors are told apart by height. Defenders start each round on the site, whose name starts with its floor.
--cuts gives the heights between one floor and the next instead, bottom first.

--preview draws the positions on each floor image as fitted, to check by eye. --write saves the fit to
calibration.json. Run tools/import_callouts.py afterwards to update maps.json and copy the images.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage, optimize, signal

MAPS = Path(__file__).resolve().parent.parent / "maps"
WALL = 225                        # a pixel whose red, green and blue are all above this is a wall
CELL = 0.1                        # metres: each place this big counts once, however long someone stood there
SCALES = np.arange(8, 22.01, 0.4)  # pixels per metre to try
FLOORS = {"B": "Basement"}        # a site's floor, as the drill app names it


def floor_images(map_id: str, drill_src: Path | None) -> list[tuple[str, Path]]:
    """The map's floors, bottom first, with their images: from maps.json, else the drill app's folder."""
    maps = json.loads((MAPS / "maps.json").read_text(encoding="utf-8"))["maps"]
    entry = next((m for m in maps if m["id"] == map_id), None)
    if entry is None:
        sys.exit(f"no map {map_id!r} in maps.json")
    if entry["floors"]:
        return [(f["name"], MAPS / f["image"]) for f in entry["floors"]]
    if not drill_src:
        sys.exit(f"{map_id} isn't calibrated yet, so its images aren't here: pass --drill <the drill app's src folder>")
    drill = json.loads((drill_src / "callouts.json").read_text(encoding="utf-8"))["maps"]
    floors = next(m for m in drill if m["id"] == map_id)["floors"]
    return [(f["name"], drill_src / f["game"]["image"]) for f in floors if f.get("game")]


def defenders(files: list[str]) -> tuple[np.ndarray, dict[str, list[float]]]:
    """Where defenders stood (they stay indoors), as rows of x, y, z, and the heights they started each floor's sites at."""
    rows, starts = [], {}
    for name in files:
        data = json.loads(Path(name).read_text(encoding="utf-8"))
        for rnd in data.get("rounds") or [data]:
            side = next((i for i, t in enumerate(rnd["teams"]) if t.get("role") == "Defense"), None)
            team = {p["username"]: p["teamIndex"] for p in rnd["players"]}
            floor = str(rnd.get("site") or "").split(" ")[0]
            for player in (rnd.get("positions") or {}).get("players", []):
                if player["samples"] and team.get(player["username"]) == side:
                    rows.append(np.array(player["samples"])[:, 1:4])
                    starts.setdefault(FLOORS.get(floor, floor), []).append(float(rows[-1][0, 2]))
    if not rows:
        sys.exit("no positions in those files: make them with r6-dissect's --positions, from Y11 replays")
    return np.concatenate(rows), starts


def floor_cuts(names: list[str], starts: dict[str, list[float]]) -> list[float]:
    """The heights between one floor and the next: halfway, and a little up the stairs."""
    known = {i: float(np.median(starts[n])) for i, n in enumerate(names) if n in starts}
    if len(known) < min(2, len(names)):
        sys.exit(f"these matches only have sites on {', '.join(starts)}: add another match, or pass --cuts")
    slope, base = np.polyfit(list(known), list(known.values()), 1)
    z = [known.get(i, slope * i + base) for i in range(len(names))]
    return [round(float(a + b) / 2 + 0.2, 1) for a, b in zip(z, z[1:])]


def wall_lines(image: Path) -> np.ndarray:
    white = np.asarray(Image.open(image).convert("RGB")).min(axis=2) > WALL
    lamps = ndimage.binary_dilation(ndimage.binary_opening(white, np.ones((22, 22))), np.ones((5, 5)))
    return (white & ~lamps).astype(float)


def shrink(a: np.ndarray, ds: int) -> np.ndarray:
    h, w = a.shape[0] // ds, a.shape[1] // ds
    return a[:h * ds, :w * ds].reshape(h, ds, w, ds).mean(axis=(1, 3))


def whole_map(cells: list[np.ndarray], lines: list[np.ndarray], middle: np.ndarray, ds: int = 3) -> tuple[float, float, float]:
    """The scale, and the pixel the middle of the map lands on, where the gaps between places match the walls best."""
    walls = [shrink(ndimage.gaussian_filter(a, ds / 2 + 0.5), ds) for a in lines]
    walls = [(w - w.mean()) / np.linalg.norm(w - w.mean()) for w in walls]
    found = []
    for s in SCALES:
        at = [(p - middle) * [s / ds, -s / ds] for p in cells]
        edge = 2 * s / ds
        lo = np.floor(np.concatenate(at).min(0) - edge)
        w, h = (np.concatenate(at).max(0) + edge - lo).astype(int) + 1
        total, norm = 0, 0
        for p, wall in zip(at, walls):
            grid = np.zeros((h, w))
            k = (p - lo).astype(int)
            np.add.at(grid, (k[:, 1], k[:, 0]), 1)
            near, far = (ndimage.gaussian_filter(np.minimum(grid, 2), r * s / ds) for r in (0.12, 0.7))
            gaps = np.tanh(4 * far / far.max()) - np.tanh(6 * near / near.max())  # + between places, - on them
            total = total + signal.fftconvolve(np.pad(wall, ((h, h), (w, w))), gaps[::-1, ::-1], mode="valid")
            norm += (gaps ** 2).sum()
        total /= np.sqrt(norm)  # so no scale scores better for being larger
        i = np.unravel_index(total.argmax(), total.shape)
        found.append((float(total[i]), float(s), float((i[1] - w - lo[0]) * ds), float((i[0] - h - lo[1]) * ds)))
    found.sort(reverse=True)
    for f in found[:3]:
        print("  whole map: match %.3f at %.1f px/m, middle at (%.0f, %.0f)" % f)
    return found[0][1:]


def one_floor(cells: np.ndarray, wall: np.ndarray, middle: np.ndarray, start: tuple, reach: int = 70) -> tuple[float, float, float]:
    """The same for one floor, near the whole map's: where the fewest places are inside a wall."""
    s0, mx, my = start
    best = None
    for s in np.arange(s0 * 0.91, s0 * 1.07, 0.1):
        k = np.floor((cells - middle) * [s, -s] + [mx, my]).astype(int) + reach
        grid = np.zeros((wall.shape[0] + 2 * reach, wall.shape[1] + 2 * reach))
        k = k[((k >= 0) & (k < grid.shape[::-1])).all(1)]
        np.add.at(grid, (k[:, 1], k[:, 0]), 1)
        inside = signal.fftconvolve(np.pad(wall, 2 * reach), grid[::-1, ::-1], mode="valid") / max(len(k), 1)
        i = np.unravel_index(inside.argmin(), inside.shape)
        if best is None or inside[i] < best[0]:
            best = (float(inside[i]), float(s), mx + i[1] - reach, my + i[0] - reach)
    return best[1:]


def camera(cells: list[np.ndarray], lines: list[np.ndarray], middle: np.ndarray, heights: list[float], alone: list[tuple]) -> list[tuple]:
    """Every floor's fit from one camera above the map: a floor dz lower is drawn smaller, towards one fixed pixel."""
    walls = [[ndimage.gaussian_filter(a, r) for r in (3.5, 1.2)] for a in lines]

    def floors(v):
        s, k, mx, my, cx, cy = v
        size = [1 / (1 + k * (heights[-1] - z)) for z in heights]
        return [(s * q, cx + (mx - cx) * q, cy + (my - cy) * q) for q in size]

    def inside(v, sharp):
        return np.mean([ndimage.map_coordinates(w[sharp], [my - s * (p[:, 1] - middle[1]) - 0.5, mx + s * (p[:, 0] - middle[0]) - 0.5], order=1, cval=0.3).mean()
                        for (s, mx, my), p, w in zip(floors(v), cells, walls)])

    best = None
    h, w = lines[0].shape
    for k in (0.002, 0.006):
        for cx in (-0.5 * w, 0.5 * w, 1.5 * w):
            for cy in (-0.5 * h, 0.5 * h, 1.5 * h):
                v = np.array([*alone[-1][:1], k, *alone[-1][1:], cx, cy])
                for sharp in (0, 1):
                    steps = np.vstack([v, v + np.diag([0.2, 0.002, 5, 5, 300, 300])])
                    fit = optimize.minimize(inside, v, args=(sharp,), method="Nelder-Mead",
                                            options={"initial_simplex": steps, "maxiter": 350, "xatol": 0.01, "fatol": 1e-6})
                    v = fit.x
                if best is None or fit.fun < best.fun:
                    best = fit
    print(f"  camera: {best.fun:.1%} of places inside a wall")
    return floors(best.x)


def preview(points: list[np.ndarray], images: list[Path], worlds: list[list[float]], folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for p, image, (a, b, c, d, e, f) in zip(points, images, worlds):
        im = Image.open(image).convert("RGB")
        draw = ImageDraw.Draw(im)
        draw.point([(a * x + b * y + c, d * x + e * y + f) for x, y in p], fill=(255, 60, 40))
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

    names, images = zip(*floor_images(args.map, args.drill))
    xyz, starts = defenders(args.files)
    cuts = [float(v) for v in args.cuts.split(",")] if args.cuts else floor_cuts(names, starts)
    if len(cuts) != len(images) - 1:
        sys.exit(f"{len(images)} floors need {len(images) - 1} cuts")
    level = np.digitize(xyz[:, 2], cuts)
    points = [xyz[level == k][:, :2] for k in range(len(images))]
    if empty := [n for n, p in zip(names, points) if len(p) < 500]:
        sys.exit(f"hardly anyone was on {', '.join(empty)} in these matches: add another match")
    heights = [float(np.median(xyz[level == k][:, 2])) for k in range(len(images))]
    middle = np.median(xyz[:, :2], axis=0)
    cells = []
    for p in points:
        c = (np.unique(np.floor(p / CELL), axis=0) + 0.5) * CELL
        lo, hi = np.percentile(c, 0.3, axis=0) - 1.5, np.percentile(c, 99.7, axis=0) + 1.5
        cells.append(c[((c > lo) & (c < hi)).all(1)])
    print(f"{len(xyz)} positions; floors cut at heights {cuts}")

    lines = [wall_lines(i) for i in images]
    start = whole_map(cells, lines, middle)
    alone = [one_floor(c, ndimage.gaussian_filter(a, 1.5), middle, start) for c, a in zip(cells, lines)]
    fits = camera(cells, lines, middle, heights, alone)
    worlds = []
    for name, one, (s, mx, my) in zip(names, alone, fits):
        print(f"  {name}: {s:.2f} px/m, middle at ({mx:.0f}, {my:.0f}); on its own {one[0]:.2f} px/m ({one[1]:.0f}, {one[2]:.0f})")
        worlds.append([round(float(v), 2) + 0 for v in (s, 0, mx - s * middle[0], 0, -s, my + s * middle[1])])

    if args.preview:
        preview(points, images, worlds, args.preview)
    if args.write:
        path = MAPS / "calibration.json"
        cal = json.loads(path.read_text(encoding="utf-8"))
        cal["maps"][args.map] = {"floors": worlds, "cuts": cuts, "from": f"{len(args.files)} match(es), {len(xyz)} positions"}
        rows = ",\n".join(f"    {json.dumps(k)}: {json.dumps(v)}" for k, v in sorted(cal["maps"].items()))
        path.write_text(f'{{\n  "about": {json.dumps(cal["about"])},\n  "maps": {{\n{rows}\n  }}\n}}\n', encoding="utf-8")
        print("saved to", path, "- now run tools/import_callouts.py")


if __name__ == "__main__":
    main()
