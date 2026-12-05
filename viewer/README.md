# Replay viewer

`replay-viewer.js` plays a match's rounds back on the map: every player a dot that leaves a
dotted trail, full-round trails, heat maps over many matches and the time spent at each callout.
It reads r6-dissect's positions (`r6-dissect <match folder> --positions -o match.json`, Year 11
replays and newer). It's one file with no dependencies: the Windows app's **Replays** pages
(`scripts/replay.py`, `scripts/heatmaps.py`, through `scripts/replay_view.py`) and the browser
edition both load it.

```js
R6Replay.mount(element, {
  maps,       // maps/maps.json
  images,     // {"bank_1f.webp": url, ...}, or imageBase: "maps/" to load them from a folder
  matches,    // [{id, label, data, ours}]: data is r6-dissect's JSON; ours (0 or 1) is your team
  view,       // "replay" (default), "trails" or "heat"
});
```

Your team is drawn in cool colours as circles and the other team in warm colours as diamonds.
Each player keeps one colour and one number (1-5) for the whole match, so the shape and number
still tell players apart when the colours are hard to tell apart.

**Round replay.** The timeline under the scrubber marks the start of the action phase, every kill
(yours and theirs) and every plant and defuse; click a mark to go to it. Beside the clock, how
many are alive on each side ("4 v 3", your team first); in the list, each player's kills so far. Click a player, on the
map or in the list, to follow them: the map changes floor with them and, zoomed in, keeps them in
the middle until you drag it. Zoom with the wheel or the buttons on the map, or with two fingers on
a phone; drag to move around and double-click to see the whole map again. With the viewer focused:

| Key | Does |
|---|---|
| Space | play / pause |
| ← → | back / forward 5 s |
| , . | back / forward one frame (0.2 s) |
| Home End | the start / the end of the round |
| [ ] | the round before / after (Full trails too) |
| + - 0 | zoom in / out / the whole map (every view) |

The speed, the trail length and whether callout names show are kept in the browser for the next
time you open a replay (for the page only when the browser blocks site storage).

**Heat maps** list the time spent at each callout and in how many of the rounds someone was there
(2 s or more, so walking through doesn't count): "CEO 4/5" is a spot they hold most rounds. They
can also mark where the players picked got kills, died and planted, keeping to the same filters,
or only each round's first kill (where they won or lost the opening fight). Click a mark to watch
that moment in the round replay. Teamkills show in the kill feed but don't count as kills.

## Tests

`node viewer/test_replay_viewer.cjs` checks the viewer's reading of r6-dissect's JSON without a
page: positions between samples, which team is yours, the score and how each round was won, the
timeline, and what the heat maps count with each filter. `scripts/test_replay_view.py` runs it
when Node.js is installed.

## Maps

`maps/maps.json` lists every map with its floors and callouts, taken from the callout drill app.
A map is drawn on its floor images once it's **lined up**: its entry in `maps/calibration.json`
says where replay positions land on each floor's image (`floors`, bottom first: `[a, b, c, d, e, f]`
puts the point (x, y) at pixel (a·x + b·y + c, d·x + e·y + f)), and the heights between its floors
(`cuts`). Each floor has its own, as the images are drawn from a camera high above the map: a floor
further up is a little larger. A map that isn't lined up yet is drawn on a 5 m grid, north up.

**Bank, Clubhouse, Fortress, Kafe, Nighthaven and Villa** are lined up. Border, Chalet and Lair have
callouts but no replays to line them up with yet. To line up a map, from one of its Year 11 replays
(a match of 5 or more rounds is plenty, and more matches fit better):

```sh
r6-dissect <match folder> --positions -o match.json
python viewer/tools/calibrate.py chalet match.json --drill <the drill app's src folder> --preview fit/
# look at the fit/*.png images: the dots should all be on floor, none on walls; then
python viewer/tools/calibrate.py chalet match.json --drill <the drill app's src folder> --write
python viewer/tools/import_callouts.py <the drill app's src folder>
```

`calibrate.py` needs numpy, scipy and Pillow. `import_callouts.py` rewrites `maps.json` and copies
the floor images of every lined-up map into `maps/`. Run it again after changing callouts in the
drill app.

Replays contain player names: keep `match.json` and the preview images out of the repository.
