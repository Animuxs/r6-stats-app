/*
 * R6 Match Stats' replay viewer: every round played back on the map, full-round trails, heat maps
 * and time per callout, from r6-dissect's positions (r6-dissect <match> --positions).
 * One file, no dependencies; the Windows app and the browser edition both load it.
 *
 *   R6Replay.mount(element, {
 *     maps,          // maps/maps.json
 *     images,        // {"bank_1f.webp": url, ...}; or imageBase: "maps/" to load them from a folder
 *     matches,       // [{id, label, data, ours}]: data is r6-dissect's JSON for a match (or one round);
 *                    // ours (0 or 1), if known, is which of its teams is yours
 *     ourNames,      // names your team plays under, to tell which team is yours when ours isn't given
 *     view,          // "replay" (default), "trails" or "heat"
 *     round,         // the first match's round to open on: its place in the match, from 1, as the stats count
 *                    // them (round 2 of a replay begun in the game's round 3 is the game's round 4)
 *   })
 *
 * Your team is drawn in cool colours as circles, the other team in warm colours as diamonds; each
 * player keeps one colour and number (1-5) for the whole match.
 */
(function () {
  "use strict";

  const OURS = ["#3d8fd6", "#88f3f1", "#23c79d", "#7c5cf0", "#c9b6ff"];
  const THEIRS = ["#ee3a24", "#ff9630", "#f6d23c", "#ff6fcf", "#ffd0c0"];
  // heat: one hue per team, from dark (a little time) to light (the most time), over the dimmed map
  const HEAT = { ours: [[18, 56, 118], [48, 132, 228], [196, 230, 255]], theirs: [[112, 34, 8], [238, 110, 34], [255, 228, 172]] };
  const INK = "#0b1118";
  const TRAIL = 15;                 // seconds of trail behind each player
  const SPEEDS = [0.5, 1, 2, 4, 8];
  const TRAILS = ["15", "full", "off"];
  const PREFS = "r6r-prefs";        // the speed, trails and callout names picked, kept on this browser for next time
  const FRAME = 0.2;                // seconds a step (, and .) moves: one sample at 5 a second
  const JUMP = 5;                   // seconds the arrow keys move
  const LEAD = 3;                   // seconds before an event that clicking it seeks to
  const ZOOM = 1.4;                 // how much the zoom buttons and keys (+ -) zoom a press
  const HOLD = 0.3;                 // samples further apart than this: the player stood still in between
  const STEP = 0.5;                 // seconds between the positions a heat map counts
  const PRESENT = 2;                // seconds at a callout in a round to count as there that round, not passing through
  const LEVELS = ["Basement", "1F", "2F", "3F"], DEFAULT_CUTS = [-2, 2, 6];
  const ROLE = { Attack: "A", Defense: "D" };
  // how a round was won (r6-dissect's winCondition)
  const WON_BY = { KilledOpponents: "elimination", DisabledDefuser: "defuser disabled", DefusedBomb: "defuser went off",
    Time: "time ran out", SecuredArea: "area secured", ExtractedHostage: "hostage extracted" };

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const key = (s) => String(s ?? "").replace(/Y\d+(S\d+)?$/i, "").toLowerCase().replace(/[^a-z0-9]/g, "");
  const mmss = (s) => { s = Math.max(0, Math.round(s)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

  // ------------------------------------------------------------------ data --
  /** Index of the last sample at or before t, -1 if none. */
  function lastAt(samples, t) {
    let lo = 0, hi = samples.length - 1, k = -1;
    while (lo <= hi) {
      const m = (lo + hi) >> 1;
      if (samples[m][0] <= t) { k = m; lo = m + 1; } else hi = m - 1;
    }
    return k;
  }

  /** [x, y, z, yaw] at time t, null before the player's first sample (a moment before it, `hold`
   *  seconds, they're there already: defenders are placed a fraction of a second into the round).
   *  Samples further apart than `hold` seconds: the player stood still in between. */
  function posAt(samples, t, hold = HOLD) {
    const i = lastAt(samples, t);
    if (i < 0) return samples.length && samples[0][0] - t <= hold ? samples[0].slice(1, 5) : null;
    const a = samples[i], b = samples[i + 1];
    if (!b || b[0] - a[0] > hold) return [a[1], a[2], a[3], a[4]];
    const f = (t - a[0]) / (b[0] - a[0]);
    let turn = b[4] - a[4];
    if (turn > 180) turn -= 360; else if (turn < -180) turn += 360;
    return [a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f, a[3] + (b[3] - a[3]) * f, a[4] + turn * f];
  }

  function findMap(maps, name) {
    const k = key(name);
    return (maps?.maps || []).find((m) => [m.id, m.name, ...(m.aliases || [])].some((a) => key(a) === k)) || null;
  }

  function niceMapName(map, name) {
    if (map) return map.name;
    return String(name || "Unknown map").replace(/Y\d+(S\d+)?$/i, "").replace(/([a-z])([A-Z])/g, "$1 $2");
  }

  function readMatch(src, index, maps, ourNames) {
    const data = src.data || src;
    const list = Array.isArray(data.rounds) ? data.rounds : [data];
    const first = list[0] || {};
    const teams = [0, 1].map((t) => first.teams?.[t]?.name || `Team ${t + 1}`);
    let ours = src.ours === 0 || src.ours === 1 ? src.ours : -1;
    if (ours < 0 && ourNames?.length) ours = teams.findIndex((n) => ourNames.some((o) => key(o) && key(o) === key(n)));
    if (ours < 0) {
      const rec = (first.players || []).find((p) => p.id != null && p.id === first.recordingPlayerID);
      if (rec) ours = rec.teamIndex;
    }
    if (ours !== 0 && ours !== 1) ours = 0;
    // a colour and number per player for the whole match: their place in their team, by name
    const roster = [[], []];
    for (const r of list) for (const p of r.positions?.players || []) {
      if ((p.teamIndex === 0 || p.teamIndex === 1) && !roster[p.teamIndex].includes(p.username)) roster[p.teamIndex].push(p.username);
    }
    for (const r of roster) r.sort((a, b) => a.localeCompare(b, undefined, { sensitivity: "base" }));
    const mapName = first.map?.name ?? first.map ?? "";
    const map = findMap(maps, mapName);
    const match = { id: String(src.id ?? index), label: src.label || `Match ${index + 1}`, map, mapKey: map ? map.id : key(mapName),
      mapName: niceMapName(map, mapName), teams, ours, roster, rounds: [] };
    list.forEach((r, i) => { if (r.positions) match.rounds.push(readRound(r, i, match)); });
    return match;
  }

  // the round a match opens on: the one at `place` in it (from 1, as the stats count them: the Coach's "Round 2",
  // which the game numbers more in a replay begun partway through the match), else its first
  function startRound(match, place) {
    return Math.max(0, match.rounds.findIndex((r) => r.at === place));
  }

  function readRound(r, i, match) {
    const pos = r.positions;
    const ops = new Map((r.players || []).map((p) => [p.username, p.operator?.name || ""])); // names are the replay's: a Map, so "constructor" is just a name
    // a kill of someone on the killer's own team (or themselves) is marked: it isn't a kill of theirs
    const team = new Map((pos.players || []).map((p) => [p.username, p.teamIndex]));
    const events = (pos.events || []).map((e) => (e.type === "Kill" && team.has(e.username) && team.get(e.username) === team.get(e.target) ? { ...e, teamkill: true } : e))
      .sort((a, b) => a.t - b.t);
    const deaths = new Map(); // killed (a kill's target) or not (a death's username: a fall, their own explosive)
    // data thinned to fewer samples a second (positions.hz) still glides between them
    const hold = Math.max(HOLD, 1.5 / (pos.hz || 5));
    for (const e of events) {
      const who = e.type === "Kill" ? e.target : e.type === "Death" ? e.username : "";
      if (who && !deaths.has(who)) deaths.set(who, e.t);
    }
    const players = (pos.players || []).filter((p) => p.teamIndex === 0 || p.teamIndex === 1).map((p) => {
      const slot = Math.max(0, match.roster[p.teamIndex].indexOf(p.username));
      const own = p.teamIndex === match.ours;
      return { name: p.username, team: p.teamIndex, slot, own, color: (own ? OURS : THEIRS)[slot % 5], op: ops.get(p.username) || "",
        samples: p.samples || [], hold, death: deaths.get(p.username) ?? null };
    }).sort((a, b) => (a.own === b.own ? 0 : a.own ? -1 : 1) || a.slot - b.slot);
    const clock = pos.clock || [];
    const jumps = [];
    for (let k = 1; k < clock.length; k++) if (clock[k][1] > clock[k - 1][1]) jumps.push(clock[k][0]);
    const end = Math.max(clock.at(-1)?.[0] || 0, ...players.map((p) => p.samples.at(-1)?.[0] || 0), ...events.map((e) => e.t));
    const winner = (r.teams || []).findIndex((t) => t.won);
    const planted = events.find((e) => e.type === "DefuserPlantComplete");
    const score = [0, 1].map((t) => r.teams?.[t]?.startingScore);
    // n: the game's number for it, from 1; at: its place in the match, from 1, as the stats count them
    return { n: (r.roundNumber ?? i) + 1, at: r.place ?? i + 1, site: r.site || "", roles: [0, 1].map((t) => r.teams?.[t]?.role || ""), winner,
      wonBy: winner >= 0 ? WON_BY[r.teams[winner].winCondition] || "" : "", score: score.every(Number.isFinite) ? score : null,
      clock, action: jumps[0] ?? null, planted: planted ? planted.t : null, end, players, events, warnings: pos.warnings || [] };
  }

  /** What the round's timeline marks: kills (by whose team), the plant and disable, and when the
   *  action phase starts; f is where along the round (0 to 1). */
  function timeline(r, ours) {
    const span = r.end || 1, out = [];
    if (r.action != null) out.push({ t: r.action, f: r.action / span, kind: "action", label: "Action phase" });
    for (const e of r.events) {
      if (e.type === "Kill") {
        const killer = r.players.find((p) => p.name === e.username), victim = r.players.find((p) => p.name === e.target);
        const team = killer ? killer.team : victim ? 1 - victim.team : -1;
        out.push({ t: e.t, f: e.t / span, kind: e.teamkill || team < 0 ? "kill" : team === ours ? "kill-ours" : "kill-theirs",
          label: `${e.username || "Someone"} ✕ ${e.target || "someone"}${e.teamkill ? " (teamkill)" : ""}` });
      } else if (e.type === "Death") {
        out.push({ t: e.t, f: e.t / span, kind: "kill", label: `${e.username || "Someone"} died` });
      } else if (e.type === "DefuserPlantComplete" || e.type === "DefuserDisableComplete") {
        out.push({ t: e.t, f: e.t / span, kind: e.type === "DefuserPlantComplete" ? "plant" : "disable",
          label: `${e.username || "Someone"} ${e.type === "DefuserPlantComplete" ? "planted the defuser" : "disabled the defuser"}` });
      }
    }
    return out.sort((a, b) => a.t - b.t);
  }

  const inPhase = (phase, r, t) => phase === "prep" ? r.action == null || t < r.action : phase === "action" ? r.action != null && t >= r.action : true;

  /** Where the chosen players spent their time over the matches: seconds per grid cell of each floor
   *  (grids, gw by gh cells of `cell` image pixels) and per callout (rows, elsewhere: outside any),
   *  with the rounds someone was there (rows[].rounds), and where they got kills, died and planted (marks). `f` holds the filters (round, side, phase,
   *  player); pick(match, team) says whether a team's players count. */
  function heatCount(geo, matches, f, pick) {
    const cell = Math.max(geo.w, geo.h) / 260, gw = Math.ceil(geo.w / cell), gh = Math.ceil(geo.h / cell);
    const grids = geo.floors.map(() => new Float32Array(gw * gh));
    const time = new Map(); // "floor|callout" -> seconds
    const present = new Map(); // "floor|callout" -> rounds someone was there
    const marks = [], people = new Set();
    let rounds = 0, total = 0;
    const named = (lvl, u, v) => (geo.calibrated ? calloutAt(geo.floors[lvl], u / geo.w, v / geo.h) : null);
    for (const m of matches) for (const r of m.rounds) {
      if (f.round !== "all" && String(r.n) !== String(f.round)) continue;
      const counts = (p) => p && pick(m, p.team) && (f.player === "all" || p.name === f.player) && (f.side === "all" || r.roles[p.team] === f.side) && p.samples.length;
      const opening = r.events.find((e) => e.type === "Kill" && !e.teamkill);  // the round's first fight
      const mark = (kind, p, t, other, first = false) => {
        const q = posAt(p.samples, t, p.hold);
        if (!q || !inPhase(f.phase, r, t)) return;
        const lvl = levelOf(geo.cuts, q[2]), [u, v] = onFloor(geo, lvl, q[0], q[1]);
        marks.push({ kind, floor: lvl, u, v, t, who: p.name, other: other || "", where: named(lvl, u, v) || "", first, match: m, round: r });
      };
      let counted = false;
      const here = new Map(); // this round's seconds per callout
      for (const p of r.players) {
        if (!counts(p)) continue;
        let t0 = p.samples[0][0], t1 = p.death ?? r.end;
        if (f.phase === "prep") t1 = Math.min(t1, r.action ?? t1);
        if (f.phase === "action") t0 = Math.max(t0, r.action ?? Infinity);
        if (p.death != null) {
          const by = r.events.find((e) => e.type === "Kill" && e.target === p.name);
          mark("death", p, p.death, by?.username, by != null && by === opening);
        }
        if (t1 <= t0) continue;
        counted = true;
        people.add(p.name);
        let i = 0;
        for (let t = Math.ceil(t0 / STEP) * STEP; t < t1; t += STEP) {
          while (i + 1 < p.samples.length && p.samples[i + 1][0] <= t) i++;
          const q = p.samples[i], lvl = levelOf(geo.cuts, q[3]);
          const [u, v] = onFloor(geo, lvl, q[1], q[2]);
          const gx = Math.floor(u / cell), gy = Math.floor(v / cell);
          if (gx >= 0 && gy >= 0 && gx < gw && gy < gh) grids[lvl][gy * gw + gx] += STEP;
          total += STEP;
          const k = lvl + "|" + (named(lvl, u, v) || "");
          time.set(k, (time.get(k) || 0) + STEP);
          here.set(k, (here.get(k) || 0) + STEP);
        }
      }
      for (const [k, sec] of here) if (sec >= PRESENT) present.set(k, (present.get(k) || 0) + 1);
      for (const e of r.events) {
        const p = r.players.find((x) => x.name === e.username);
        if (!counts(p)) continue;
        if (e.type === "Kill" && !e.teamkill) mark("kill", p, e.t, e.target, e === opening);
        else if (e.type === "DefuserPlantComplete") mark("plant", p, e.t);
      }
      if (counted) rounds++;
    }
    const perFloor = grids.map(() => 0), rows = [];
    let elsewhere = 0;
    for (const [k, sec] of time) {
      const [lvl, name] = k.split("|");
      perFloor[+lvl] += sec;
      if (name) rows.push({ floor: +lvl, name, sec, rounds: present.get(k) || 0 }); else elsewhere += sec;
    }
    rows.sort((x, y) => y.sec - x.sec);
    return { cell, gw, gh, grids, rows, elsewhere, perFloor, total, rounds, players: people.size, marks };
  }

  function prepCallouts(callouts) {
    return (callouts || []).map((c) => {
      const pts = (c.zone || []).flat();
      const box = pts.length ? [Math.min(...pts.map((p) => p[0])), Math.min(...pts.map((p) => p[1])), Math.max(...pts.map((p) => p[0])), Math.max(...pts.map((p) => p[1]))] : null;
      return { ...c, box };
    });
  }

  /** Where a map's positions go: on its floor images when calibrated, else on a grid around them. */
  function geometry(matches) {
    const m = matches[0].map;
    if (m?.floors.length) {
      return { calibrated: true, w: m.w, h: m.h, cuts: m.cuts,
        floors: m.floors.map((f) => ({ name: f.name, image: f.image, world: f.world, callouts: prepCallouts(f.callouts) })) };
    }
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    const used = new Set();
    for (const match of matches) for (const r of match.rounds) for (const p of r.players) for (const s of p.samples) {
      x0 = Math.min(x0, s[1]); x1 = Math.max(x1, s[1]); y0 = Math.min(y0, s[2]); y1 = Math.max(y1, s[2]);
      used.add(levelOf(DEFAULT_CUTS, s[3]));
    }
    if (!isFinite(x0)) { x0 = y0 = -40; x1 = y1 = 40; }
    const pad = 6, s = 1000 / Math.max(x1 - x0 + 2 * pad, y1 - y0 + 2 * pad);
    const world = [s, 0, (pad - x0) * s, 0, -s, (y1 + pad) * s];
    return { calibrated: false, w: (x1 - x0 + 2 * pad) * s, h: (y1 - y0 + 2 * pad) * s,
      cuts: DEFAULT_CUTS, grid: 5 * s, floors: LEVELS.map((name, i) => ({ name, image: null, world, callouts: [], hidden: !used.has(i) })) };
  }

  /** A position's pixel on a floor's image. Each floor has its own place: the images are drawn from a
   *  camera above the map, so a floor further up is a little larger and further over. */
  function onFloor(geo, lvl, x, y) {
    const [a, b, c, d, e, f] = geo.floors[lvl].world;
    return [a * x + b * y + c, d * x + e * y + f];
  }

  function levelOf(cuts, z) {
    let i = 0;
    while (i < cuts.length && z >= cuts[i]) i++;
    return i;
  }

  function inZone(zone, x, y) {
    let inside = false;
    for (const ring of zone) for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const [xi, yi] = ring[i], [xj, yj] = ring[j];
      if ((yi > y) !== (yj > y) && x < (xj - xi) * (y - yi) / (yj - yi) + xi) inside = !inside;
    }
    return inside;
  }

  function calloutAt(floor, gx, gy) {
    for (const c of floor.callouts) {
      const b = c.box;
      if (b && gx >= b[0] && gx <= b[2] && gy >= b[1] && gy <= b[3] && inZone(c.zone, gx, gy)) return c.name;
    }
    return null;
  }

  function blur(grid, w, h, r) {
    const tmp = new Float32Array(grid.length);
    for (let pass = 0; pass < 3; pass++) {
      for (let y = 0; y < h; y++) {      // across
        let acc = 0;
        for (let x = -r; x < w + r; x++) {
          if (x + r < w) acc += grid[y * w + x + r];
          if (x - r - 1 >= 0) acc -= grid[y * w + x - r - 1];
          if (x >= 0 && x < w) tmp[y * w + x] = acc / (2 * r + 1);
        }
      }
      for (let x = 0; x < w; x++) {      // down
        let acc = 0;
        for (let y = -r; y < h + r; y++) {
          if (y + r < h) acc += tmp[(y + r) * w + x];
          if (y - r - 1 >= 0) acc -= tmp[(y - r - 1) * w + x];
          if (y >= 0 && y < h) grid[y * w + x] = acc / (2 * r + 1);
        }
      }
    }
  }

  function ramp(stops, v) {
    const f = v * (stops.length - 1), i = Math.min(stops.length - 2, Math.floor(f)), u = f - i;
    return stops[i].map((c, k) => Math.round(c + (stops[i + 1][k] - c) * u));
  }

  // a heat ramp's colours, 256 steps from least to most time (RGBA: fainter where there was less),
  // worked out once per ramp rather than for every cell of every picture
  const SHADES = new Map();
  function shades(stops) {
    let lut = SHADES.get(stops);
    if (!lut) {
      lut = new Uint8ClampedArray(256 * 4);
      for (let k = 0; k < 256; k++) lut.set([...ramp(stops, k / 255), Math.round(255 * (0.3 + 0.62 * k / 255))], k * 4);
      SHADES.set(stops, lut);
    }
    return lut;
  }

  /** A floor's heat as RGBA pixels, one per grid cell (gw by gh), or null if nobody was there:
   *  blurred, scaled to its busiest cells (the top 1.5% all show as the most) and coloured by `stops`. */
  function heatPixels(grid, gw, gh, stops) {
    if (!grid.some((v) => v > 0)) return null;
    blur(grid, gw, gh, 2);
    const vals = grid.filter((v) => v > 0).sort();  // a typed array: sorted as numbers
    const top = vals[Math.floor(vals.length * 0.985)] || vals.at(-1), lut = shades(stops);
    const px = new Uint8ClampedArray(gw * gh * 4);
    for (let k = 0; k < grid.length; k++) {
      const v = Math.min(1, grid[k] / top);
      if (v < 0.04) continue;
      const at = Math.round(v * 255) * 4;
      px[k * 4] = lut[at]; px[k * 4 + 1] = lut[at + 1]; px[k * 4 + 2] = lut[at + 2]; px[k * 4 + 3] = lut[at + 3];
    }
    return px;
  }

  // ------------------------------------------------------------- styling --
  const CSS = `
.r6r { --r6r-bg: var(--bg, #080e19); --r6r-panel: var(--panel, #101d2c); --r6r-row: var(--row, #152437); --r6r-border: var(--border, #293b51);
  --r6r-text: var(--text, #f2f6fb); --r6r-dim: var(--dim, #a8b8ca); --r6r-accent: var(--accent, #52d5f2); --r6r-atk: var(--atk, #e8924a); --r6r-def: var(--def, #6aa4dd);
  color: var(--r6r-text); font: 14px/1.4 var(--sans, 'IBM Plex Sans', 'Segoe UI', system-ui, sans-serif); outline: none; }
.r6r * { box-sizing: border-box; }
.r6r button, .r6r select { font: inherit; color: var(--r6r-text); background: var(--r6r-row); border: 1px solid var(--r6r-border); border-radius: 3px; padding: 5px 10px; cursor: pointer; min-height: 32px; }
.r6r button:hover, .r6r select:hover { border-color: var(--r6r-accent); }
.r6r button:focus-visible, .r6r select:focus-visible, .r6r li:focus-visible { outline: 2px solid var(--r6r-accent); outline-offset: 1px; }
.r6r button[aria-pressed="true"], .r6r button[aria-selected="true"] { border-color: var(--r6r-accent); color: var(--r6r-accent); }
.r6r-top { display: flex; flex-wrap: wrap; gap: 8px 16px; align-items: center; justify-content: space-between; margin-bottom: 10px; }
.r6r-views { display: flex; gap: 4px; }
.r6r-views button { font-family: var(--display, 'Barlow Condensed', 'Arial Narrow', sans-serif); font-size: 1.05rem; text-transform: uppercase; letter-spacing: .02em; background: none; border: 0; border-bottom: 3px solid transparent; border-radius: 0; padding: 6px 10px; }
.r6r-views button[aria-selected="true"] { border-bottom-color: var(--r6r-accent); }
.r6r-pick { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; min-width: 0; max-width: 100%; }
.r6r-pick label { display: flex; gap: 6px; align-items: center; color: var(--r6r-dim); font-size: .8rem; min-width: 0; max-width: 100%; }
.r6r-pick select { min-width: 0; flex: 0 1 auto; max-width: 440px; }
.r6r-sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
.r6r-more { margin-top: 6px; min-height: 26px !important; padding: 2px 10px !important; font-size: .8rem !important; }
.r6r-body { display: grid; grid-template-columns: minmax(0, 1fr) 300px; gap: 14px; }
.r6r.r6r-narrow .r6r-body { grid-template-columns: minmax(0, 1fr); }
.r6r-floors { display: flex; gap: 4px; margin-bottom: 6px; flex-wrap: wrap; }
.r6r-floors button { padding: 3px 12px; min-height: 30px; font-size: .85rem; }
.r6r-floors button small { color: var(--r6r-dim); margin-left: 4px; }
.r6r-stage { position: relative; width: 100%; height: var(--r6r-stage-h, min(70vh, 720px)); max-height: var(--r6r-stage-h, min(70vh, 720px)); min-height: 240px; background: #05080d; border: 1px solid var(--r6r-border); border-radius: 4px; overflow: hidden; touch-action: none; }
.r6r-stage canvas { position: absolute; inset: 0; width: 100%; height: 100%; cursor: grab; }
.r6r-stage canvas.r6r-drag { cursor: grabbing; }
.r6r-zoom { position: absolute; right: 8px; top: 8px; display: flex; flex-direction: column; gap: 4px; }
.r6r-zoom button { width: 32px; padding: 0; background: rgba(16, 29, 44, .88); }
.r6r-note { position: absolute; left: 8px; bottom: 8px; right: 50px; color: var(--r6r-dim); font-size: .75rem; pointer-events: none; text-shadow: 0 1px 2px #000; }
.r6r-tip { position: absolute; pointer-events: none; background: rgba(8, 14, 25, .94); border: 1px solid var(--r6r-border); border-radius: 3px; padding: 6px 9px; font-size: .8rem; white-space: nowrap; z-index: 2; }
.r6r-tip b { display: block; }
.r6r-tip span { color: var(--r6r-dim); }
.r6r-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 8px; }
.r6r-tl { flex: 1 1 100%; min-width: 0; }
.r6r-tl input[type=range] { display: block; width: 100%; margin: 0; accent-color: var(--r6r-accent); }
.r6r-marks { position: relative; height: 16px; }
.r6r .r6r-mark { position: absolute; top: 0; width: 16px; height: 16px; min-height: 0; padding: 0; margin-left: -8px; background: none; border: 0; border-radius: 0; }
.r6r .r6r-mark::before { content: ""; position: absolute; left: 4px; top: 4px; width: 8px; height: 8px; box-shadow: 0 0 0 1.5px ${INK}; }
.r6r-mark.r6r-kill-ours::before { background: ${OURS[0]}; border-radius: 50%; }
.r6r-mark.r6r-kill-theirs::before { background: ${THEIRS[0]}; transform: rotate(45deg) scale(.9); }
.r6r-mark.r6r-kill::before { background: var(--r6r-dim); border-radius: 50%; }
.r6r-mark.r6r-plant::before, .r6r-mark.r6r-disable::before { clip-path: polygon(50% 0, 100% 25%, 100% 75%, 50% 100%, 0 75%, 0 25%); box-shadow: none; width: 10px; height: 10px; left: 3px; top: 3px; }
.r6r-mark.r6r-plant::before { background: #ff5a3c; } .r6r-mark.r6r-disable::before { background: #3ddc84; }
.r6r .r6r-mark.r6r-action::before { left: 7px; top: 0; width: 2px; height: 14px; background: var(--r6r-dim); box-shadow: none; }
.r6r .r6r-mark:hover::before, .r6r .r6r-mark:focus-visible::before { outline: 2px solid var(--r6r-text); outline-offset: 1px; }
.r6r-steps { display: inline-flex; gap: 2px; }
.r6r-shows button { display: inline-flex; align-items: center; gap: 6px; }
.r6r-shows button small { color: var(--r6r-dim); }
.r6r-key { display: inline-block; width: 10px; height: 10px; box-shadow: 0 0 0 1.5px ${INK}; }
.r6r-key-kill.ours { background: ${OURS[0]}; border-radius: 50%; } .r6r-key-kill.theirs { background: ${THEIRS[0]}; transform: rotate(45deg) scale(.85); }
.r6r-key-death { box-shadow: none; background: linear-gradient(45deg, transparent 40%, currentColor 40% 60%, transparent 60%), linear-gradient(-45deg, transparent 40%, currentColor 40% 60%, transparent 60%); }
.r6r-key-death.ours { color: ${OURS[0]}; } .r6r-key-death.theirs { color: ${THEIRS[0]}; }
.r6r-key-plant { box-shadow: none; background: #ff5a3c; clip-path: polygon(50% 0, 100% 25%, 100% 75%, 50% 100%, 0 75%, 0 25%); }
.r6r-keys span { white-space: nowrap; }
.r6r-keys kbd { display: inline-block; min-width: 18px; padding: 0 4px; margin-right: 2px; border: 1px solid var(--r6r-border); border-bottom-width: 2px; border-radius: 3px; font: .7rem var(--mono, monospace); text-align: center; color: var(--r6r-text); }
.r6r .r6r-step { padding: 2px 10px; font-size: 1.1rem; line-height: 1; }
.r6r button:disabled { opacity: .4; cursor: default; border-color: var(--r6r-border); }
.r6r-time { font: 600 1rem var(--mono, 'IBM Plex Mono', Consolas, monospace); min-width: 104px; text-align: center; font-variant-numeric: tabular-nums; }
.r6r-alive { font: 600 1rem var(--mono, 'IBM Plex Mono', Consolas, monospace); font-variant-numeric: tabular-nums; white-space: nowrap; }
.r6r-alive small { color: var(--r6r-dim); font: 400 .75rem system-ui, sans-serif; }
.r6r-seg { display: inline-flex; }
.r6r-seg button { border-radius: 0; margin-left: -1px; padding: 5px 9px; }
.r6r-seg button:first-child { border-radius: 3px 0 0 3px; margin-left: 0; }
.r6r-seg button:last-child { border-radius: 0 3px 3px 0; }
.r6r-seg-label { color: var(--r6r-dim); font-size: .8rem; margin-right: 4px; }
.r6r-side { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
.r6r-card { background: var(--r6r-panel); border: 1px solid var(--r6r-border); border-radius: 4px; padding: 10px 12px; }
.r6r-card h4 { margin: 0 0 6px; font: 600 1rem var(--display, 'Barlow Condensed', 'Arial Narrow', sans-serif); text-transform: uppercase; letter-spacing: .02em; display: flex; align-items: center; gap: 6px; }
.r6r-card h4 small { color: var(--r6r-dim); font: .75rem var(--sans, sans-serif); text-transform: none; margin-left: auto; }
.r6r-role { display: inline-grid; place-items: center; width: 18px; height: 18px; border-radius: 2px; font: 700 11px var(--mono, monospace); color: ${INK}; }
.r6r-role.A { background: var(--r6r-atk); } .r6r-role.D { background: var(--r6r-def); }
.r6r ul, .r6r ol { list-style: none; margin: 0; padding: 0; }
.r6r-players li { display: grid; grid-template-columns: 22px minmax(0, 1fr) auto; gap: 2px 8px; align-items: center; padding: 4px 4px; border-radius: 3px; cursor: pointer; }
.r6r-players li:hover { background: var(--r6r-row); }
.r6r-players li.r6r-faded { color: var(--r6r-dim); }
/* the players not picked fade, their text still readable (4.5:1 or more) */
.r6r-players li.r6r-faded svg { opacity: .35; }
.r6r-players li.r6r-faded small, .r6r-players li.r6r-faded .r6r-where { opacity: .7; }
.r6r-players li.r6r-dead .r6r-name { text-decoration: line-through; text-decoration-color: var(--r6r-dim); }
.r6r-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.r6r-name small, .r6r-where { color: var(--r6r-dim); font-size: .75rem; }
.r6r-where { text-align: right; white-space: nowrap; max-width: 110px; overflow: hidden; text-overflow: ellipsis; }
.r6r-feed li { display: flex; gap: 8px; padding: 3px 4px; font-size: .8rem; cursor: pointer; border-radius: 3px; align-items: baseline; }
.r6r-feed li:hover { background: var(--r6r-row); }
.r6r-feed time { color: var(--r6r-dim); font: .75rem var(--mono, monospace); min-width: 34px; }
.r6r-feed time.r6r-defuse { color: #ff7a5c; }
.r6r-feed .r6r-empty { color: var(--r6r-dim); cursor: default; }
.r6r-who { white-space: nowrap; }
.r6r-who svg { width: 14px; height: 14px; vertical-align: -2px; margin-right: 3px; }
.r6r-hint { color: var(--r6r-dim); font-size: .75rem; margin: 6px 0 0; }
.r6r-legend { display: flex; align-items: center; gap: 8px; margin-top: 8px; color: var(--r6r-dim); font-size: .8rem; flex-wrap: wrap; }
.r6r-legend i { display: inline-block; width: 140px; height: 10px; border-radius: 2px; }
.r6r-table { width: 100%; border-collapse: collapse; font-size: .8rem; font-variant-numeric: tabular-nums; }
.r6r-table th { text-align: left; color: var(--r6r-dim); font-weight: 500; padding: 4px; border-bottom: 1px solid var(--r6r-border); }
.r6r-table td { padding: 4px; border-bottom: 1px solid rgba(41, 59, 81, .5); }
.r6r-table tr[data-act] { cursor: pointer; }
.r6r-table tr[data-act]:hover td { background: var(--r6r-row); }
.r6r-table tr.r6r-on td { background: var(--r6r-row); }
.r6r-table td.r6r-num { text-align: right; font-family: var(--mono, monospace); }
.r6r-table td small { color: var(--r6r-dim); }
.r6r-bar { height: 6px; border-radius: 0 3px 3px 0; min-width: 2px; }
.r6r-message { padding: 28px; text-align: center; color: var(--r6r-dim); border: 1px dashed var(--r6r-border); border-radius: 4px; }
`;

  function injectCss(doc) {
    if (doc.getElementById("r6r-css")) return;
    const style = doc.createElement("style");
    style.id = "r6r-css";
    style.textContent = CSS;
    doc.head.appendChild(style);
  }

  /** A player's mark for lists: their shape, colour and number. */
  function swatch(p) {
    const shape = p.own ? `<circle cx="11" cy="11" r="9" fill="${p.color}" stroke="${INK}" stroke-width="2"/>`
      : `<path d="M11 1 L21 11 L11 21 L1 11 Z" fill="${p.color}" stroke="${INK}" stroke-width="2"/>`;
    return `<svg width="22" height="22" viewBox="0 0 22 22" aria-hidden="true">${shape}<text x="11" y="15" text-anchor="middle" font-size="11" font-weight="700" font-family="system-ui,sans-serif" fill="${INK}">${p.slot + 1}</text></svg>`;
  }

  /** The settings kept from last time that are still ones the viewer has. */
  function readPrefs(stored) {
    const p = stored && typeof stored === "object" ? stored : {}, out = {};
    if (SPEEDS.includes(p.speed)) out.speed = p.speed;
    if (TRAILS.includes(p.trail)) out.trail = p.trail;
    if (typeof p.labels === "boolean") out.labels = p.labels;
    return out;
  }

  // the browser's storage can be missing or refuse (a private window, blocked site data): then
  // the settings last for the page only
  function loadPrefs() {
    try { return readPrefs(JSON.parse(window.localStorage.getItem(PREFS))); } catch { return {}; }
  }

  function savePrefs(s) {
    try { window.localStorage.setItem(PREFS, JSON.stringify({ speed: s.speed, trail: s.trail, labels: s.labels })); } catch { /* kept for this page */ }
  }

  // -------------------------------------------------------------- viewer --
  class Viewer {
    constructor(root, opts) {
      this.root = root;
      this.opts = opts;
      this.maps = opts.maps || { maps: [] };
      this.images = {};
      this.matches = (opts.matches || []).map((m, i) => readMatch(m, i, this.maps, opts.ourNames || [])).filter((m) => m.rounds.length);
      this.geos = new Map();
      for (const m of this.matches) {
        if (!this.geos.has(m.mapKey)) this.geos.set(m.mapKey, geometry(this.matches.filter((o) => o.mapKey === m.mapKey)));
        m.geo = this.geos.get(m.mapKey);
      }
      const first = this.matches[0];
      this.s = { view: ["replay", "trails", "heat"].includes(opts.view) ? opts.view : "replay", mi: 0, ri: 0, floor: 0, t: 0, playing: false,
        speed: 1, trail: "15", labels: false, focus: new Set(), follow: true, zoom: 1, panX: 0, panY: 0,
        heat: { map: first ? first.mapKey : "", match: "all", team: "them", side: "all", phase: "all", round: "all", player: "all", floor: null, hl: null, all: false,
          show: { kill: false, death: false, plant: false }, first: false } };
      Object.assign(this.s, loadPrefs());
      this.hits = [];
      this.build();
      if (first) this.selectRound(0, startRound(first, opts.round));
      this.render();
    }

    // ---------------------------------------------------------- state --
    get match() { return this.matches[this.s.mi]; }
    get round() { return this.match?.rounds[this.s.ri]; }
    get geo() { return this.s.view === "heat" ? this.geos.get(this.s.heat.map) : this.match?.geo; }
    get floorIndex() {
      if (this.s.view !== "heat") return this.s.floor;
      if (this.s.heat.floor != null) return this.s.heat.floor;
      const per = this.heatData().perFloor; // until a floor is picked: the one where they spent the most time
      return per.indexOf(Math.max(...per));
    }

    selectRound(mi, ri) {
      this.pause();
      if (mi !== this.s.mi) this.s.focus.clear(); // the players picked stay picked from round to round
      this.s.mi = mi; this.s.ri = ri;
      const r = this.round, geo = this.match.geo;
      this.s.t = this.s.view === "trails" ? r.end : 0;
      // start on the floor where players spent the action phase
      const count = geo.floors.map(() => 0);
      for (const p of r.players) for (const s of p.samples) if (r.action == null || s[0] >= r.action) count[levelOf(geo.cuts, s[3])]++;
      this.s.floor = count.indexOf(Math.max(...count));
      for (const n of this.s.focus) if (!r.players.some((p) => p.name === n)) this.s.focus.delete(n);
      this.followLevel = null;
    }

    play() {
      const r = this.round;
      if (!r) return;
      if (this.s.t >= r.end - 0.05) this.s.t = 0;
      this.s.playing = true;
      this.last = performance.now();
      const tick = (now) => {
        if (!this.s.playing) return;
        this.s.t = Math.min(r.end, this.s.t + (now - this.last) / 1000 * this.s.speed);
        this.last = now;
        if (this.s.t >= r.end) this.s.playing = false;
        this.live();
        if (this.s.playing) this.raf = requestAnimationFrame(tick);
      };
      this.raf = requestAnimationFrame(tick);
      this.syncControls();
    }

    pause() {
      if (!this.s.playing) return;
      this.s.playing = false;
      cancelAnimationFrame(this.raf);
      this.syncControls();
    }

    /** Show only these players (or everyone again); one player alone is followed. */
    toggleFocus(name) {
      const f = this.s.focus;
      f.has(name) ? f.delete(name) : f.add(name);
      this.s.follow = true;
      this.followLevel = null;
      this.sideHtml = null;
      this.renderSide();
      this.draw();
    }

    /** The player the replay follows: the one player picked, if just one is. */
    followed() {
      if (this.s.view !== "replay" || this.s.focus.size !== 1) return null;
      const [name] = this.s.focus;
      return this.round.players.find((p) => p.name === name) || null;
    }

    /** Keep the followed player in sight: their floor when they change floors (a floor picked by
     *  hand stays until they do), and the camera on them while zoomed in (until panned by hand). */
    follow() {
      const p = this.followed();
      if (!p) return;
      const geo = this.geo, t = p.death != null ? Math.min(this.s.t, p.death) : this.s.t, q = posAt(p.samples, t, p.hold);
      if (!q) return;
      const lvl = levelOf(geo.cuts, q[2]);
      if (lvl !== this.followLevel) {
        this.followLevel = lvl;
        if (lvl !== this.s.floor) { this.s.floor = lvl; this.sideHtml = null; this.renderFloors(); }
      }
      if (this.s.zoom > 1 && this.s.follow) {
        const [u, v] = onFloor(geo, this.floorIndex, q[0], q[1]), { k, cx, cy } = this.view(true);
        this.s.panX = this.el.canvas.clientWidth / 2 - u * k - cx;
        this.s.panY = this.el.canvas.clientHeight / 2 - v * k - cy;
      }
    }

    /** The round before (-1) or after (1) this one, if there is one. */
    stepRound(d) {
      const ri = this.s.ri + d;
      if (!this.round || ri < 0 || ri >= this.match.rounds.length) return;
      this.selectRound(this.s.mi, ri);
      this.sideHtml = this.floorsHtml = null;
      this.render();
    }

    seek(t) {
      const r = this.round;
      if (!r) return;
      this.s.t = clamp(t, 0, r.end);
      this.live();
    }

    // ----------------------------------------------------------- DOM --
    build() {
      injectCss(this.root.ownerDocument);
      this.root.classList.add("r6r");
      this.root.tabIndex = 0;
      if (this.opts.stageHeight) this.root.style.setProperty("--r6r-stage-h", this.opts.stageHeight);
      if (!this.matches.length) {
        this.root.innerHTML = `<div class="r6r-message">${esc(this.opts.emptyMessage || "No player positions in these replays. Positions are read from Year 11 replays and newer.")}</div>`;
        return;
      }
      this.root.innerHTML = `
        <div class="r6r-top"><div class="r6r-views" role="tablist" aria-label="Views">
          <button role="tab" data-view="replay">Round replay</button><button role="tab" data-view="trails">Full trails</button><button role="tab" data-view="heat">Heat map</button>
        </div><div class="r6r-pick"></div></div>
        <div class="r6r-body"><div class="r6r-main">
          <div class="r6r-floors" role="tablist" aria-label="Floors"></div>
          <div class="r6r-stage"><canvas role="img"></canvas>
            <div class="r6r-zoom"><button data-act="zoom-in" title="Zoom in (+)" aria-label="Zoom in">+</button><button data-act="zoom-out" title="Zoom out (-)" aria-label="Zoom out">−</button><button data-act="zoom-fit" title="Fit the map (0)" aria-label="Fit the map">⤢</button></div>
            <div class="r6r-note"></div><div class="r6r-tip" hidden></div></div>
          <div class="r6r-controls"></div>
        </div><aside class="r6r-side"></aside></div>`;
      const q = (sel) => this.root.querySelector(sel);
      this.el = { pick: q(".r6r-pick"), floors: q(".r6r-floors"), stage: q(".r6r-stage"), canvas: q("canvas"), note: q(".r6r-note"), tip: q(".r6r-tip"),
        controls: q(".r6r-controls"), side: q(".r6r-side") };
      this.ctx = this.el.canvas.getContext("2d");
      this.paint = new Painter(this.ctx);
      this.root.addEventListener("click", (e) => this.onClick(e));
      this.root.addEventListener("change", (e) => this.onChange(e));
      this.root.addEventListener("input", (e) => { if (e.target.dataset.act === "scrub") { this.pause(); this.seek(+e.target.value); } });
      this.root.addEventListener("keydown", (e) => this.onKey(e));
      this.bindPointer();
      const ro = new ResizeObserver(() => {
        this.root.classList.toggle("r6r-narrow", this.root.clientWidth < 820);
        this.fitStage();
        this.draw();
      });
      ro.observe(this.root);
      ro.observe(this.el.stage);
    }

    /** As tall as the map at this width, up to the stage's height. */
    fitStage() {
      const geo = this.geo, w = this.el.stage.clientWidth;
      if (!geo || !w) return;
      const h = Math.round(w * geo.h / geo.w) + "px";
      if (this.el.stage.style.height !== h) this.el.stage.style.height = h;
    }

    render() {
      if (!this.matches.length) return;
      this.fitStage();
      for (const b of this.root.querySelectorAll("[data-view]")) b.setAttribute("aria-selected", String(b.dataset.view === this.s.view));
      this.renderPick();
      this.renderFloors();
      this.renderControls();
      this.renderSide();
      this.draw();
    }

    /** What changes as the round plays: the map, the clock and the lists, at most 4 times a second. */
    live() {
      this.draw();
      this.syncControls();
      const beat = Math.floor(this.s.t * 4);
      if (beat !== this.beat) { this.beat = beat; this.renderSide(); this.renderFloors(); }
    }

    /** The scrubber, clock and play button brought up to date in place: rebuilt, the scrubber would
     *  stop following a drag, and the play button would lose the keyboard's focus. */
    syncControls() {
      const c = this.el.controls, s = this.s;
      const scrub = c.querySelector("[data-act=scrub]");
      if (scrub && this.root.ownerDocument.activeElement !== scrub) scrub.value = s.t;
      // written only when they change: the clock ticks once a second, not once a frame
      const put = (el, text) => { if (el && el.textContent !== text) el.textContent = text; };
      put(c.querySelector(".r6r-time"), this.clockLabel());
      put(c.querySelector(".r6r-alive b"), this.aliveLabel());
      const play = c.querySelector("[data-act=play]");
      if (play && play.dataset.on !== String(s.playing)) {
        play.dataset.on = String(s.playing);
        play.textContent = s.playing ? "❚❚" : "▶";
        play.setAttribute("aria-label", s.playing ? "Pause" : "Play");
      }
    }

    renderPick() {
      const s = this.s, opt = (v, label, on) => `<option value="${esc(v)}"${on ? " selected" : ""}>${esc(label)}</option>`;
      let html = "";
      if (s.view !== "heat") {
        if (this.matches.length > 1) {
          html += `<label>Match <select data-set="mi">${this.matches.map((m, i) => opt(i, key(m.label).includes(key(m.mapName)) ? m.label : `${m.label} · ${m.mapName}`, i === s.mi)).join("")}</select></label>`;
        }
        const rounds = this.match.rounds, step = (d, label, on) =>
          `<button class="r6r-step" data-act="round" data-v="${d}" aria-label="${label}" title="${label} (${d < 0 ? "[" : "]"})"${on ? "" : " disabled"}>${d < 0 ? "‹" : "›"}</button>`;
        html += `<label>Round <select data-set="ri" title="${esc(this.roundLabel(this.match, this.round))}">${rounds.map((r, i) => opt(i, this.roundLabel(this.match, r), i === s.ri)).join("")}</select></label>`
          + `<span class="r6r-steps">${step(-1, "Previous round", s.ri > 0)}${step(1, "Next round", s.ri < rounds.length - 1)}</span>`;
      } else {
        const h = s.heat, maps = [...this.geos.keys()];
        const onMap = this.matches.filter((m) => m.mapKey === h.map);
        if (maps.length > 1) html += `<label>Map <select data-set="h.map">${maps.map((k) => opt(k, this.matches.find((m) => m.mapKey === k).mapName, k === h.map)).join("")}</select></label>`;
        if (onMap.length > 1) html += `<label>Match <select data-set="h.match">${opt("all", `All ${onMap.length} matches`, h.match === "all")}${onMap.map((m) => opt(m.id, m.label, m.id === h.match)).join("")}</select></label>`;
        const opponents = [...new Set(onMap.map((m) => m.teams[1 - m.ours]))];
        const ourName = onMap[0].teams[onMap[0].ours];
        html += `<label>Team <select data-set="h.team">${opt("them", opponents.length === 1 ? `${opponents[0]} (opponent)` : "Opponents", h.team === "them")}${opt("us", `${ourName} (your team)`, h.team === "us")}${opponents.length > 1 ? opponents.map((n) => opt("name:" + n, n, h.team === "name:" + n)).join("") : ""}</select></label>`;
        const played = (side) => onMap.some((m) => (h.match === "all" || m.id === h.match) && m.rounds.some((r) => r.roles.some((role, t) => role === side && this.heatTeam(m, t))));
        const sideOpt = (v) => opt(v, played(v) ? v : `${v} (no rounds)`, h.side === v);
        html += `<label>Side <select data-set="h.side">${opt("all", "Both sides", h.side === "all")}${sideOpt("Attack")}${sideOpt("Defense")}</select></label>`;
        html += `<label>Phase <select data-set="h.phase">${opt("all", "Whole round", h.phase === "all")}${opt("prep", "Preparation", h.phase === "prep")}${opt("action", "Action", h.phase === "action")}</select></label>`;
        const chosen = this.heatMatches();
        if (chosen.length === 1) {
          const labels = chosen[0].rounds.map((r) => [r.n, this.roundLabel(chosen[0], r)]);
          const cur = labels.find(([n]) => String(n) === String(h.round));
          html += `<label>Round <select data-set="h.round" title="${esc(cur ? cur[1] : "All rounds")}">${opt("all", "All rounds", !cur)}${labels.map(([n, label]) => opt(n, label, n === cur?.[0])).join("")}</select></label>`;
        }
        const names = [...new Set(chosen.flatMap((m) => m.rounds.flatMap((r) => r.players.filter((p) => this.heatTeam(m, p.team)).map((p) => p.name))))].sort((a, b) => a.localeCompare(b));
        html += `<label>Player <select data-set="h.player">${opt("all", "Everyone", h.player === "all")}${names.map((n) => opt(n, n, n === h.player)).join("")}</select></label>`;
      }
      this.el.pick.innerHTML = html;
    }

    roundLabel(m, r) {
      const ours = m.ours, role = r.roles[ours] ? ` · ${r.roles[ours] === "Attack" ? "attacking" : "defending"}` : "";
      const result = r.winner === ours ? " · won" : r.winner === 1 - ours ? " · lost" : "";
      const score = r.score ? ` (${r.score[ours]}–${r.score[1 - ours]})` : "";
      return `R${r.n}${score}${r.site ? " · " + r.site : ""}${role}${result}`;
    }

    renderFloors() {
      const geo = this.geo;
      if (!geo) return;
      const counts = geo.floors.map(() => 0);
      if (this.s.view === "replay") {
        for (const p of this.round.players) {
          if (p.death != null && p.death <= this.s.t) continue;
          const q = posAt(p.samples, this.s.t, p.hold);
          if (q) counts[levelOf(geo.cuts, q[2])]++;
        }
      }
      let extra = (i) => (this.s.view === "replay" ? `<small>${counts[i]}</small>` : "");
      if (this.s.view === "heat") {
        const h = this.heatData();
        extra = (i) => (h.total ? `<small>${Math.round(100 * h.perFloor[i] / h.total)}%</small>` : "");
      }
      const html = geo.floors.map((f, i) => f.hidden ? "" : `<button role="tab" data-act="floor" data-v="${i}" aria-selected="${i === this.floorIndex}">${esc(f.name)}${extra(i)}</button>`).join("");
      if (html !== this.floorsHtml) { this.el.floors.innerHTML = html; this.floorsHtml = html; }
    }

    renderControls() {
      const s = this.s, r = this.round, c = this.el.controls;
      if (s.view === "heat") {
        const team = this.s.heat.team === "us" ? "ours" : "theirs";
        const grad = HEAT[team].map((v) => `rgb(${v})`).join(",");
        const h = this.heatData();
        const counts = { kill: 0, death: 0, plant: 0 };
        for (const m of h.marks) if (this.markKept(m)) counts[m.kind]++;
        const firsts = h.marks.some((m) => m.first);
        const toggle = (kind, label) => `<button data-act="show" data-v="${kind}" aria-pressed="${s.heat.show[kind]}"${counts[kind] ? "" : " disabled"}>
          <span class="r6r-key r6r-key-${kind} ${team}"></span>${label} <small>${counts[kind]}</small></button>`;
        c.innerHTML = `<div class="r6r-legend"><span>Less time</span><i style="background:linear-gradient(90deg,${grad})"></i><span>More time</span>
          <span>${h.rounds} round${h.rounds === 1 ? "" : "s"}, ${h.players} player${h.players === 1 ? "" : "s"}</span>
          <button data-act="labels" aria-pressed="${s.labels}">Callout names</button></div>
          <div class="r6r-legend r6r-shows"><span>Mark where they</span>${toggle("kill", "got kills")}${toggle("death", "died")}${toggle("plant", "planted")}
          <button data-act="first" aria-pressed="${s.heat.first}"${firsts ? "" : " disabled"} title="Only each round's first kill: where they won or lost the opening fight">First kill only</button>
          <span class="r6r-hint">Click a mark to watch it.</span></div>`;
        return;
      }
      if (s.view === "trails") {
        c.innerHTML = `<span class="r6r-hint">Every step of the round: a hollow ring where each player started, ✕ where they died. Click a player to show only theirs.</span>
          <button data-act="labels" aria-pressed="${s.labels}">Callout names</button>`;
        return;
      }
      const seg = (act, items, on) => `<span class="r6r-seg">${items.map(([v, label]) => `<button data-act="${act}" data-v="${v}" aria-pressed="${String(v) === String(on)}">${label}</button>`).join("")}</span>`;
      const marks = timeline(r, this.match.ours).map((m) => `<button class="r6r-mark r6r-${m.kind}" data-act="${m.kind === "action" ? "to-action" : "seek"}" data-t="${m.t}"
        style="left:calc(8px + (100% - 16px) * ${clamp(m.f, 0, 1).toFixed(4)})" title="${esc(`${this.clockAt(m.t)} · ${m.label}`)}" aria-label="${esc(`${this.clockAt(m.t)}: ${m.label}`)}"></button>`).join("");
      c.innerHTML = `<div class="r6r-tl"><input type="range" data-act="scrub" min="0" max="${r.end}" step="0.1" value="${s.t}" aria-label="Round time">
          <div class="r6r-marks">${marks}</div></div>
        <button data-act="play" data-on="${s.playing}" aria-label="${s.playing ? "Pause" : "Play"}" title="Play or pause (Space)" style="min-width:44px">${s.playing ? "❚❚" : "▶"}</button>
        <span class="r6r-time">${esc(this.clockLabel())}</span>
        <span class="r6r-alive" title="Players alive: your team v the opponent"><b>${this.aliveLabel()}</b> <small>alive</small></span>
        ${r.action != null ? `<button data-act="to-action" title="Jump to the end of the preparation phase">Action ⏭</button>` : ""}
        <span><span class="r6r-seg-label">Speed</span>${seg("speed", SPEEDS.map((v) => [v, v + "×"]), s.speed)}</span>
        <span><span class="r6r-seg-label">Trails</span>${seg("trail", TRAILS.map((v) => [v, { 15: "15 s", full: "Full round", off: "Off" }[v]]), s.trail)}</span>
        <button data-act="labels" aria-pressed="${s.labels}">Callout names</button>`;
    }

    /** Players alive now, your team first: "4 v 3". */
    aliveLabel() {
      const r = this.round, t = this.s.t, ours = this.match.ours, n = [0, 0];
      for (const p of r.players) if (p.death == null || p.death > t) n[p.team === ours ? 0 : 1]++;
      return `${n[0]} v ${n[1]}`;
    }

    clockLabel() {
      const r = this.round, t = this.s.t;
      if (!r) return "";
      const k = lastAt(r.clock, t);
      const shown = k >= 0 ? r.clock[k][1] : r.clock[0]?.[1] ?? 0;
      const phase = r.action == null || t < r.action ? "Prep " : r.planted != null && t >= r.planted ? "Planted " : "";
      return phase + mmss(shown);
    }

    renderSide() {
      const s = this.s, side = this.el.side;
      if (s.view === "heat") { side.innerHTML = this.calloutTable(); return; }
      const m = this.match, r = this.round;
      const kills = (name) => {
        const n = r.events.filter((e) => e.type === "Kill" && !e.teamkill && e.username === name && e.t <= s.t).length;
        return n ? ` · ${n} kill${n === 1 ? "" : "s"}` : "";
      };
      const teams = [m.ours, 1 - m.ours].map((t) => {
        const role = r.roles[t];
        const rows = r.players.filter((p) => p.team === t).map((p) => {
          const dead = p.death != null && p.death <= s.t;
          const q = dead ? null : posAt(p.samples, s.t, p.hold);
          const where = dead ? `✕ ${this.clockAt(p.death)}` : q ? this.placeName(q) : s.view === "replay" ? "not out yet" : "";
          const faded = s.focus.size && !s.focus.has(p.name);
          return `<li tabindex="0" data-act="focus" data-name="${esc(p.name)}" class="${faded ? "r6r-faded" : ""} ${dead ? "r6r-dead" : ""}" title="${esc(p.name)}">${swatch(p)}
            <span class="r6r-name">${esc(p.name)} <small>${esc(p.op)}${kills(p.name)}</small></span><span class="r6r-where">${esc(where)}</span></li>`;
        }).join("");
        return `<div class="r6r-card"><h4>${role ? `<span class="r6r-role ${ROLE[role]}" title="${esc(role)}">${ROLE[role]}</span>` : ""}${esc(m.teams[t])}<small>${t === m.ours ? "your team" : "opponent"}${r.winner === t ? ` · won the round${r.wonBy ? ` (${esc(r.wonBy)})` : ""}` : ""}</small></h4><ul class="r6r-players">${rows}</ul></div>`;
      }).join("");
      let shown = r.events.filter((e) => e.type === "Kill" || e.type === "Death" || e.type.startsWith("Defuser"));
      shown = s.view === "trails" ? shown : shown.filter((e) => e.t <= s.t).slice(-8).reverse();
      const feed = shown.map((e) => {
        // names in the text's colour (a player's own colour can be too dark to read), beside their mark
        const who = (n) => { const p = r.players.find((x) => x.name === n); return p ? `<b class="r6r-who">${swatch(p)}${esc(n)}</b>` : esc(n || "someone"); };
        const what = e.type === "Kill" ? `${who(e.username)} ✕ ${who(e.target)}${e.teamkill ? " <small>(teamkill)</small>" : e.headshot ? " <small>(headshot)</small>" : ""}`
          : e.type === "Death" ? `${who(e.username)} died`
          : `${who(e.username)} ${{ DefuserPlantStart: "started planting", DefuserPlantComplete: "planted the defuser", DefuserDisableStart: "started disabling", DefuserDisableComplete: "disabled the defuser" }[e.type] || esc(e.type)}`;
        const defuse = r.planted != null && e.t > r.planted;
        return `<li tabindex="0" data-act="seek" data-t="${e.t}"><time${defuse ? ` class="r6r-defuse" title="Defuser timer"` : ""}>${this.clockAt(e.t)}</time><span>${what}</span></li>`;
      }).join("") || `<li class="r6r-empty">Nothing yet.</li>`;
      const one = this.followed();
      const hint = s.focus.size ? `<p class="r6r-hint">${one ? `Following ${esc(one.name)}: the map changes floors with them, and zoomed in, keeps them in the middle.`
        : `Showing ${s.focus.size === 1 ? "one player" : s.focus.size + " players"}.`} <button data-act="focus-clear" style="min-height:24px;padding:1px 8px">Show everyone</button></p>`
        : `<p class="r6r-hint">Click players to follow only them.</p>`;
      const key = (what, ...k) => `<span>${k.map((x) => `<kbd>${x}</kbd>`).join("")} ${what}</span>`;
      const keys = `<p class="r6r-hint r6r-keys">${[...(s.view === "replay" ? [key("play or pause", "Space"), key(`${JUMP} s`, "←", "→"), key("step", ",", ".")] : []),
        key("round", "[", "]"), key("zoom", "+", "-")].join(" · ")}</p>`;
      const warned = r.warnings.length ? `<p class="r6r-hint">Some of this round couldn't be read: ${esc(r.warnings.join(" "))}</p>` : "";
      const html = teams + `<div class="r6r-card"><h4>${s.view === "trails" ? "Kills and plants" : "Kill feed"}</h4><ol class="r6r-feed">${feed}</ol></div>` + hint + keys + warned;
      if (html !== this.sideHtml) { side.innerHTML = html; this.sideHtml = html; }
    }

    /** Where a player's position is, for the list and the tips: its callout, after its floor when
     *  that isn't the floor shown. Named when asked for, not on every frame. */
    placeName(q) {
      const geo = this.match.geo, lvl = levelOf(geo.cuts, q[2]), [u, v] = onFloor(geo, lvl, q[0], q[1]);
      const name = geo.calibrated ? calloutAt(geo.floors[lvl], u / geo.w, v / geo.h) : null;
      return (lvl !== this.s.floor ? geo.floors[lvl].name + " " : "") + (name || "");
    }

    clockAt(t, r = this.round) {
      const k = lastAt(r.clock, t);
      const shown = k >= 0 ? r.clock[k][1] : 0;
      return (r.action == null || t < r.action ? "P " : "") + mmss(shown);
    }

    // ------------------------------------------------------------ heat --
    heatMatches() {
      const h = this.s.heat;
      return this.matches.filter((m) => m.mapKey === h.map && (h.match === "all" || m.id === h.match));
    }

    heatTeam(m, team) {
      const h = this.s.heat.team;
      if (h === "us") return team === m.ours;
      if (h === "them") return team !== m.ours;
      return m.teams[team] === h.slice(5);
    }

    /** heatCount for the heat map's filters, with a picture per floor; kept until a filter changes. */
    heatData() {
      const h = this.s.heat, id = JSON.stringify([h.map, h.match, h.team, h.side, h.phase, h.round, h.player]);
      if (this.heatCache?.id === id) return this.heatCache;
      const geo = this.geos.get(h.map), matches = this.heatMatches();
      const found = heatCount(geo, matches, { ...h, round: matches.length === 1 ? h.round : "all" }, (m, team) => this.heatTeam(m, team));
      const ramps = HEAT[h.team === "us" ? "ours" : "theirs"];
      const canvases = found.grids.map((g) => {
        const px = heatPixels(g, found.gw, found.gh, ramps);
        if (!px) return null;
        const cv = this.root.ownerDocument.createElement("canvas");
        cv.width = found.gw; cv.height = found.gh;
        const cx = cv.getContext("2d"), img = cx.createImageData(found.gw, found.gh);
        img.data.set(px);
        cx.putImageData(img, 0, 0);
        return cv;
      });
      this.heatCache = { ...found, id, canvases };
      return this.heatCache;
    }

    calloutTable() {
      const geo = this.geos.get(this.s.heat.map), h = this.heatData(), hl = this.s.heat.hl;
      if (!h.total) return `<div class="r6r-card"><h4>Time per callout</h4><p class="r6r-hint">No positions for these filters.</p></div>`;
      if (!geo.calibrated) return `<div class="r6r-card"><h4>Time per callout</h4><p class="r6r-hint">${esc(this.geoName())} isn't lined up with its map yet, so positions can't be named. Send a match on it to have it added.</p></div>`;
      const color = (this.s.heat.team === "us" ? OURS : THEIRS)[0];
      const LIMIT = 12, list = this.s.heat.all ? h.rows : h.rows.slice(0, LIMIT);
      const top = h.rows[0]?.sec || 1;  // the bars compare callouts: the time outside them has its share alone
      const row = (r) => {
        const on = r.name && hl && hl.floor === r.floor && hl.name === r.name;
        const per = r.sec / Math.max(1, h.rounds);
        return `<tr ${r.name ? `data-act="hl" data-floor="${r.floor}" data-name="${esc(r.name)}" tabindex="0"` : ""} class="${on ? "r6r-on" : ""}">
          <td>${r.name ? `${esc(r.name)} <small>${esc(geo.floors[r.floor].name)}</small>` : "<small>Outside or between callouts</small>"}</td>
          <td class="r6r-num">${per < 10 ? per.toFixed(1) : Math.round(per)}s</td>
          <td class="r6r-num"${r.name ? ` title="Someone was there for ${PRESENT} s or more in ${r.rounds} of ${h.rounds} rounds"` : ""}>${r.name ? `${r.rounds}/${h.rounds}` : ""}</td>
          <td style="width:24%">${r.name ? `<div class="r6r-bar" style="width:${(100 * r.sec / top).toFixed(1)}%;background:${color}"></div>` : ""}</td>
          <td class="r6r-num">${Math.round(100 * r.sec / h.total)}%</td></tr>`;
      };
      const rows = list.map(row).join("") + (h.elsewhere ? row({ name: "", sec: h.elsewhere }) : "");
      const more = h.rows.length > LIMIT ? `<button class="r6r-more" data-act="more">${this.s.heat.all ? "Show the top " + LIMIT : `Show all ${h.rows.length} callouts`}</button>` : "";
      return `<div class="r6r-card"><h4>Time per callout<small>per round, players added up</small></h4>
        <table class="r6r-table"><thead><tr><th scope="col">Callout</th><th scope="col">Time</th><th scope="col" title="Rounds someone was there">Rounds</th><th scope="col"><span class="r6r-sr">Share bar</span></th><th scope="col">Share</th></tr></thead><tbody>${rows}</tbody></table>${more}
        <p class="r6r-hint">Click a callout to outline it on the map.</p></div>`;
    }

    geoName() { return this.matches.find((m) => m.mapKey === this.s.heat.map)?.mapName || "This map"; }

    // ---------------------------------------------------------- events --
    onClick(e) {
      const b = e.target.closest("[data-view],[data-act]");
      if (!b || !this.root.contains(b)) return;
      const s = this.s;
      if (b.dataset.view) {
        const prev = s.view;
        s.view = b.dataset.view;
        this.pause();
        if (s.view === "trails") s.t = this.round.end;
        else if (prev === "trails") s.t = 0;
        this.fit();
        this.sideHtml = this.floorsHtml = null;
        this.render();
        return;
      }
      switch (b.dataset.act) {
        case "floor": if (s.view === "heat") s.heat.floor = +b.dataset.v; else s.floor = +b.dataset.v; this.sideHtml = null; this.render(); break;
        case "more": s.heat.all = !s.heat.all; this.renderSide(); break;
        case "show": s.heat.show[b.dataset.v] = !s.heat.show[b.dataset.v]; this.renderControls(); this.draw(); break;
        case "first": s.heat.first = !s.heat.first; this.renderControls(); this.draw(); break;
        case "play": s.playing ? this.pause() : this.play(); break;
        case "to-action": this.pause(); this.seek((this.round.action ?? 0) - 1); break;
        case "speed": s.speed = +b.dataset.v; savePrefs(s); this.renderControls(); break;
        case "trail": s.trail = b.dataset.v; savePrefs(s); this.renderControls(); this.draw(); break;
        case "labels": s.labels = !s.labels; savePrefs(s); this.renderControls(); this.draw(); break;
        case "seek": this.pause(); if (s.view === "trails") { s.view = "replay"; this.render(); } this.seek(+b.dataset.t - LEAD); break;
        case "round": this.stepRound(+b.dataset.v); break;
        case "focus": {
          this.toggleFocus(b.dataset.name);
          break;
        }
        case "focus-clear": s.focus.clear(); this.sideHtml = null; this.renderSide(); this.draw(); break;
        case "hl": {
          const f = +b.dataset.floor, n = b.dataset.name, hl = s.heat.hl;
          s.heat.hl = hl && hl.floor === f && hl.name === n ? null : { floor: f, name: n };
          if (s.heat.hl) s.heat.floor = f;
          this.render();
          break;
        }
        case "zoom-in": this.zoomBy(ZOOM); break;
        case "zoom-out": this.zoomBy(1 / ZOOM); break;
        case "zoom-fit": this.fit(); this.draw(); break;
      }
    }

    onChange(e) {
      const k = e.target.dataset.set;
      if (!k) return;
      const v = e.target.value, s = this.s;
      if (k === "mi") { this.selectRound(+v, 0); this.fit(); }
      else if (k === "ri") { this.selectRound(s.mi, +v); }
      else if (k.startsWith("h.")) {
        const f = k.slice(2);
        s.heat[f] = v;
        if (f === "map") { s.heat.match = "all"; s.heat.round = "all"; s.heat.player = "all"; s.heat.hl = null; this.fit(); }
        if (f === "match" || f === "team") { s.heat.round = "all"; s.heat.player = "all"; }
        if (f !== "floor") { s.heat.floor = null; s.heat.all = false; }
      }
      this.sideHtml = this.floorsHtml = null;
      this.render();
    }

    onKey(e) {
      const t = e.target;
      if ((e.key === "Enter" || e.key === " ") && t.matches("li[data-act], tr[data-act]")) { e.preventDefault(); t.click(); return; }
      // keys a focused control uses itself, and shortcuts of the browser's, are left to them
      if (e.ctrlKey || e.metaKey || e.altKey || t.closest("select, input")
        || (t.closest("button") && (e.key === " " || e.key === "Enter"))) return;
      const step = (d) => { this.pause(); this.seek(this.s.t + d); };
      const act = { "+": () => this.zoomBy(ZOOM), "=": () => this.zoomBy(ZOOM), "-": () => this.zoomBy(1 / ZOOM),
        0: () => { this.fit(); this.draw(); } };
      if (this.s.view !== "heat") Object.assign(act, { "[": () => this.stepRound(-1), "]": () => this.stepRound(1) });
      if (this.s.view === "replay") {
        Object.assign(act, { " ": () => (this.s.playing ? this.pause() : this.play()), ArrowRight: () => this.seek(this.s.t + JUMP),
          ArrowLeft: () => this.seek(this.s.t - JUMP), ".": () => step(FRAME), ",": () => step(-FRAME),
          Home: () => this.seek(0), End: () => { this.pause(); this.seek(this.round.end); } });
      }
      if (!act[e.key]) return;
      e.preventDefault();
      act[e.key]();
    }

    /** The whole map in view: no zoom, no pan. */
    fit() { this.s.zoom = 1; this.s.panX = this.s.panY = 0; }

    zoomBy(f, mx, my) {
      const s = this.s, W = this.el.canvas.clientWidth, H = this.el.canvas.clientHeight;
      if (mx == null) { mx = W / 2; my = H / 2; }
      const before = this.view(), zoom = clamp(s.zoom * f, 1, 10);
      const u = (mx - before.ox) / before.k, v = (my - before.oy) / before.k;
      s.zoom = zoom;
      const after = this.view(true);
      s.panX = mx - u * after.k - after.cx;
      s.panY = my - v * after.k - after.cy;
      if (zoom === 1) this.fit();
      this.draw();
    }

    bindPointer() {
      const cv = this.el.canvas;
      const down = new Map(); // pointer id -> where it is: two at once (fingers) pinch to zoom
      let drag = null, pinch = null;
      const at = (e) => { const r = cv.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
      const spread = () => { const [a, b] = [...down.values()]; return Math.hypot(a[0] - b[0], a[1] - b[1]) || 1; };
      cv.addEventListener("wheel", (e) => {
        e.preventDefault();
        const r = cv.getBoundingClientRect();
        this.zoomBy(e.deltaY < 0 ? 1.2 : 1 / 1.2, e.clientX - r.left, e.clientY - r.top);
      }, { passive: false });
      cv.addEventListener("pointerdown", (e) => {
        down.set(e.pointerId, at(e));
        cv.setPointerCapture(e.pointerId);
        if (down.size > 1) { pinch = spread(); drag = null; return; }
        drag = { x: e.clientX, y: e.clientY, panX: this.s.panX, panY: this.s.panY, moved: false };
      });
      cv.addEventListener("pointermove", (e) => {
        const [mx, my] = at(e);
        if (down.has(e.pointerId)) down.set(e.pointerId, [mx, my]);
        if (pinch) {
          const d = spread(), [a, b] = [...down.values()];
          this.s.follow = false;
          this.zoomBy(d / pinch, (a[0] + b[0]) / 2, (a[1] + b[1]) / 2);
          pinch = d;
          return;
        }
        if (drag) {
          const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
          if (Math.abs(dx) + Math.abs(dy) > 4) drag.moved = true;
          if (drag.moved && this.s.zoom > 1) {
            cv.classList.add("r6r-drag");
            this.s.follow = false; // panned by hand: the camera stays where it's put
            this.s.panX = drag.panX + dx; this.s.panY = drag.panY + dy;
            this.draw();
          }
          return;
        }
        this.hover(mx, my);
      });
      const lift = (e) => {
        down.delete(e.pointerId);
        if (!pinch) return false;
        if (down.size > 1) { pinch = spread(); return true; }
        // the pinch is over: a finger still down drags from here, and lifting it doesn't click
        pinch = null;
        const [rest] = down.values();
        if (rest) { const r = cv.getBoundingClientRect(); drag = { x: rest[0] + r.left, y: rest[1] + r.top, panX: this.s.panX, panY: this.s.panY, moved: true }; }
        return true;
      };
      const up = (e) => {
        cv.classList.remove("r6r-drag");
        if (lift(e)) return;
        if (drag && !drag.moved) {
          const r = cv.getBoundingClientRect(), hit = this.hitAt(e.clientX - r.left, e.clientY - r.top);
          if (hit?.mark) this.watch(hit.mark);
          else if (hit && this.s.view !== "heat") {
            this.toggleFocus(hit.p.name);
          }
        }
        drag = null;
      };
      cv.addEventListener("pointerup", up);
      cv.addEventListener("pointercancel", (e) => { lift(e); drag = null; cv.classList.remove("r6r-drag"); });
      cv.addEventListener("pointerleave", () => { this.el.tip.hidden = true; });
      cv.addEventListener("dblclick", () => { this.fit(); this.draw(); });
    }

    hitAt(mx, my) {
      let best = null, bd = 14 * 14;
      for (const h of this.hits) {
        const d = (h.x - mx) ** 2 + (h.y - my) ** 2;
        if (d < bd) { bd = d; best = h; }
      }
      return best;
    }

    hover(mx, my) {
      const tip = this.el.tip, hit = this.hitAt(mx, my);
      if (!hit) { tip.hidden = true; return; }
      if (hit.tip) tip.innerHTML = hit.tip;
      else {
        const p = hit.p, m = this.match, where = this.placeName(hit.q);
        tip.innerHTML = `<b style="color:${p.color}">${p.slot + 1} · ${esc(p.name)}</b><span>${esc(p.op)}${p.op ? " · " : ""}${esc(m.teams[p.team])}${where ? " · " + esc(where) : ""}${hit.dead ? " · dead" : ""}</span>`;
      }
      tip.hidden = false;
      const W = this.el.stage.clientWidth;
      tip.style.left = Math.min(mx + 14, W - tip.offsetWidth - 6) + "px";
      tip.style.top = Math.max(6, my - 44) + "px";
    }

    // --------------------------------------------------------- drawing --
    /** Image pixels to the canvas: k (scale) and ox, oy (offset); cx, cy: the offset before panning. */
    view(raw) {
      const geo = this.geo, W = this.el.canvas.clientWidth, H = this.el.canvas.clientHeight;
      const k = Math.min(W / geo.w, H / geo.h) * this.s.zoom;
      const cx = (W - geo.w * k) / 2, cy = (H - geo.h * k) / 2;
      if (!raw) { // keep some of the map on screen
        const mx = Math.max(0, (geo.w * k - W) / 2 + W * 0.3), my = Math.max(0, (geo.h * k - H) / 2 + H * 0.3);
        this.s.panX = clamp(this.s.panX, -mx, mx); this.s.panY = clamp(this.s.panY, -my, my);
      }
      return { k, cx, cy, ox: cx + this.s.panX, oy: cy + this.s.panY };
    }

    image(file) {
      if (!file) return null;
      let img = this.images[file];
      if (!img) {
        const src = this.opts.images?.[file] || (this.opts.imageBase != null ? this.opts.imageBase + file : null);
        if (!src) return null;
        img = this.images[file] = new Image();
        img.onload = () => this.draw();
        img.src = src;
      }
      return img.complete && img.naturalWidth ? img : null;
    }

    draw() {
      if (!this.matches.length) return;
      const cv = this.el.canvas, ctx = this.ctx, dpr = window.devicePixelRatio || 1;
      const W = cv.clientWidth, H = cv.clientHeight;
      if (!W || !H) return;
      if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.fillStyle = "#05080d";
      ctx.fillRect(0, 0, W, H);
      this.follow();
      const geo = this.geo, fi = this.floorIndex, floor = geo.floors[fi], { k, ox, oy } = this.view();
      const heat = this.s.view === "heat";
      // the floor
      ctx.save();
      ctx.setTransform(dpr * k, 0, 0, dpr * k, dpr * ox, dpr * oy);
      const img = this.image(floor.image);
      if (img) ctx.drawImage(img, 0, 0, geo.w, geo.h);
      else this.drawGrid(geo);
      ctx.fillStyle = `rgba(3, 6, 11, ${heat ? 0.55 : 0.3})`;
      ctx.fillRect(0, 0, geo.w, geo.h);
      if (heat) {
        const hc = this.heatData().canvases[fi];
        if (hc) { ctx.imageSmoothingEnabled = true; ctx.drawImage(hc, 0, 0, geo.w, geo.h); }
      }
      ctx.restore();
      const S = (x, y) => { const [u, v] = onFloor(geo, fi, x, y); return [ox + u * k, oy + v * k]; };
      this.drawCallouts(geo, floor, ox, oy, k);
      this.el.note.textContent = geo.calibrated ? "" : `${this.s.view === "heat" ? this.geoName() : this.match.mapName} isn't lined up with its map yet: positions on a 5 m grid, north up.`;
      this.el.canvas.setAttribute("aria-label", heat ? `Heat map of ${floor.name}` : `${floor.name} of ${this.match.mapName}, round ${this.round.n}`);
      this.hits = [];
      if (heat) { this.drawHeatMarks(fi, ox, oy, k); return; }
      this.drawRound(geo, fi, S);
    }

    /** Where the heat map's players got kills, died and planted, as their toggles say. */
    drawHeatMarks(fi, ox, oy, k) {
      const show = this.s.heat.show, own = this.s.heat.team === "us", color = (own ? OURS : THEIRS)[0];
      const verb = { kill: "got a kill", death: "died", plant: "planted the defuser" };
      for (const m of this.heatData().marks) {
        if (!show[m.kind] || m.floor !== fi || !this.markKept(m)) continue;
        const x = ox + m.u * k, y = oy + m.v * k;
        if (m.kind === "death") this.paint.cross(x, y, color, 0.95);
        else if (m.kind === "plant") this.paint.defuser(x, y, "#ff5a3c", "");
        else this.paint.dot(x, y, { own, color, slot: -1 }, null, 0.95);
        const what = m.kind === "kill" ? `${m.who} ✕ ${m.other}` : m.kind === "death" && m.other ? `${m.other} ✕ ${m.who}` : `${m.who} ${verb[m.kind]}`;
        this.hits.push({ x, y, mark: m, tip: `<b>${esc(what)}</b><span>${m.first ? "First kill · " : ""}${esc(m.match.label)} · R${m.round.n} · ${esc(this.clockAt(m.t, m.round))}${m.where ? " · " + esc(m.where) : ""}</span>` });
      }
    }

    /** Whether a heat map mark is kept by "First kill only" (plants always are). */
    markKept(m) {
      return !this.s.heat.first || m.kind === "plant" || m.first;
    }

    /** Watch a heat map mark: its round on the replay, from a moment before. */
    watch(m) {
      const s = this.s;
      s.view = "replay";
      this.selectRound(this.matches.indexOf(m.match), m.match.rounds.indexOf(m.round));
      const q = posAt(m.round.players.find((p) => p.name === m.who)?.samples || [], m.t);
      if (q) s.floor = levelOf(m.match.geo.cuts, q[2]);
      this.fit();
      this.sideHtml = this.floorsHtml = null;
      this.render();
      this.seek(m.t - LEAD);
    }

    drawGrid(geo) {
      const ctx = this.ctx;
      ctx.fillStyle = "#0c141e";
      ctx.fillRect(0, 0, geo.w, geo.h);
      ctx.strokeStyle = "rgba(168, 184, 202, .13)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      const { world } = geo.floors[0];
      for (let x = world[2] % geo.grid; x < geo.w; x += geo.grid) { ctx.moveTo(x, 0); ctx.lineTo(x, geo.h); }
      for (let y = world[5] % geo.grid; y < geo.h; y += geo.grid) { ctx.moveTo(0, y); ctx.lineTo(geo.w, y); }
      ctx.stroke();
    }

    drawCallouts(geo, floor, ox, oy, k) {
      const ctx = this.ctx, hl = this.s.view === "heat" ? this.s.heat.hl : null;
      if (hl && hl.floor === this.floorIndex) {
        ctx.save();
        ctx.lineWidth = 2; ctx.strokeStyle = "#ffffff"; ctx.fillStyle = "rgba(255,255,255,.08)"; ctx.setLineDash([6, 4]);
        for (const c of floor.callouts.filter((c) => c.name === hl.name)) {
          ctx.beginPath();
          for (const ring of c.zone) ring.forEach(([x, y], i) => ctx[i ? "lineTo" : "moveTo"](ox + x * geo.w * k, oy + y * geo.h * k));
          ctx.closePath(); ctx.fill("evenodd"); ctx.stroke();
        }
        ctx.restore();
      }
      if (!this.s.labels) return;
      ctx.save();
      ctx.font = "600 11px system-ui, sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
      ctx.lineWidth = 3; ctx.strokeStyle = "rgba(3,6,11,.9)"; ctx.fillStyle = "rgba(242,246,251,.88)";
      const seen = new Set();
      for (const c of floor.callouts) {
        if (seen.has(c.name)) continue;
        seen.add(c.name);
        const x = ox + c.x * geo.w * k, y = oy + c.y * geo.h * k;
        ctx.strokeText(c.name, x, y); ctx.fillText(c.name, x, y);
      }
      ctx.restore();
    }

    drawRound(geo, fi, S) {
      const ctx = this.ctx, r = this.round, s = this.s, t = s.t, focus = s.focus;
      const trails = s.view === "trails" ? "full" : s.trail;
      const alphaOf = (p) => (focus.size && !focus.has(p.name) ? 0.18 : 1);
      // trails: dotted, fading over the last 15 s
      if (trails !== "off") {
        ctx.save();
        ctx.lineCap = "round"; ctx.lineJoin = "round";
        for (const p of r.players) {
          const end = p.death != null ? Math.min(t, p.death) : t;
          const from = trails === "full" ? -1 : t - TRAIL;
          const buckets = trails === "full" ? 1 : 6;
          const paths = Array.from({ length: buckets }, () => []);
          let prev = null;
          for (let i = Math.max(0, lastAt(p.samples, from)); i < p.samples.length && p.samples[i][0] <= end; i++) {
            const q = p.samples[i];
            if (levelOf(geo.cuts, q[3]) !== fi) { prev = null; continue; }
            const pt = S(q[1], q[2]);
            if (prev) {
              const age = t - q[0], b = trails === "full" ? 0 : Math.min(buckets - 1, Math.floor(age / TRAIL * buckets));
              paths[b].push(prev, pt);
            }
            prev = pt;
          }
          paths.forEach((segs, b) => {
            if (!segs.length) return;
            ctx.globalAlpha = alphaOf(p) * (trails === "full" ? 0.85 : 0.95 - b * 0.14);
            ctx.strokeStyle = p.color;
            ctx.lineWidth = 3;
            ctx.setLineDash([0.1, 6]);
            ctx.beginPath();
            for (let i = 0; i < segs.length; i += 2) { ctx.moveTo(...segs[i]); ctx.lineTo(...segs[i + 1]); }
            ctx.stroke();
          });
          if (s.view === "trails" && p.samples.length && levelOf(geo.cuts, p.samples[0][3]) === fi) {
            const [x, y] = S(p.samples[0][1], p.samples[0][2]);
            ctx.globalAlpha = alphaOf(p); ctx.setLineDash([]); ctx.lineWidth = 2; ctx.strokeStyle = p.color;
            ctx.beginPath(); ctx.arc(x, y, 5, 0, Math.PI * 2); ctx.stroke();
          }
        }
        ctx.restore();
      }
      // the defuser
      for (const e of r.events) {
        if (e.t > t || !e.type.startsWith("Defuser") || !e.username) continue;
        const p = r.players.find((x) => x.name === e.username);
        const q = p && posAt(p.samples, e.t, p.hold);
        if (!q || levelOf(geo.cuts, q[2]) !== fi) continue;
        const [x, y] = S(q[0], q[1]);
        if (e.type === "DefuserPlantComplete" || e.type === "DefuserDisableComplete") this.paint.defuser(x, y, e.type === "DefuserPlantComplete" ? "#ff5a3c" : "#3ddc84", e.type === "DefuserPlantComplete" ? "Planted" : "Disabled");
        else if (t - e.t < 7) this.paint.ring(x, y, e.type === "DefuserPlantStart" ? "#ff5a3c" : "#3ddc84", t);
      }
      // the shot of each kill, for a moment
      for (const e of r.events) {
        if (e.type !== "Kill" || e.t > t || t - e.t > 1.5) continue;
        const a = r.players.find((x) => x.name === e.username), b = r.players.find((x) => x.name === e.target);
        const qa = a && posAt(a.samples, e.t, a.hold), qb = b && posAt(b.samples, e.t, b.hold);
        if (!qa || !qb || (levelOf(geo.cuts, qa[2]) !== fi && levelOf(geo.cuts, qb[2]) !== fi)) continue;
        const [x1, y1] = S(qa[0], qa[1]), [x2, y2] = S(qb[0], qb[1]);
        ctx.save();
        ctx.globalAlpha = 1 - (t - e.t) / 1.5; ctx.strokeStyle = a.color; ctx.lineWidth = 2;
        if (levelOf(geo.cuts, qa[2]) !== levelOf(geo.cuts, qb[2])) ctx.setLineDash([5, 4]);
        ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
        ctx.restore();
      }
      // the players: other floors first, faded, then the dead, then everyone alive on this floor
      const marks = [];
      for (const p of r.players) {
        const dead = p.death != null && p.death <= t;
        const q = dead ? posAt(p.samples, p.death, p.hold) : posAt(p.samples, t, p.hold);
        if (!q) continue;
        const lvl = levelOf(geo.cuts, q[2]);
        const [x, y] = S(q[0], q[1]);
        marks.push({ p, x, y, q, lvl, dead });
      }
      const order = (m) => (m.lvl !== fi ? 0 : m.dead ? 1 : 2);
      marks.sort((a, b) => order(a) - order(b));
      for (const m of marks) {
        const a = alphaOf(m.p);
        if (m.dead) { if (m.lvl === fi || s.view === "trails") this.paint.cross(m.x, m.y, m.p.color, (m.lvl === fi ? 1 : 0.35) * a); }
        else if (m.lvl !== fi) this.paint.dot(m.x, m.y, m.p, null, 0.5 * a, m.lvl > fi ? "↑" : "↓");
        else this.paint.dot(m.x, m.y, m.p, facing(geo.floors[fi].world, m.q[3]), a);
        if (m.lvl === fi || !m.dead) this.hits.push({ x: m.x, y: m.y, p: m.p, q: m.q, dead: m.dead });
      }
    }
  }

  /** Which way a yaw (degrees, 0 along the world's +X) points on the floor image: a unit vector. */
  function facing(world, yaw) {
    const [a, b, , d, e] = world, rad = yaw * Math.PI / 180;
    const dx = a * Math.cos(rad) + b * Math.sin(rad), dy = d * Math.cos(rad) + e * Math.sin(rad), n = Math.hypot(dx, dy) || 1;
    return [dx / n, dy / n];
  }

  /** The marks the map is drawn with, on a 2D canvas context: players, deaths, the defuser, a pulse. */
  class Painter {
    constructor(ctx) { this.ctx = ctx; }

    shape(x, y, own, r) {
      const ctx = this.ctx;
      ctx.beginPath();
      if (own) ctx.arc(x, y, r, 0, Math.PI * 2);
      else { const d = r * 1.22; ctx.moveTo(x, y - d); ctx.lineTo(x + d, y); ctx.lineTo(x, y + d); ctx.lineTo(x - d, y); ctx.closePath(); }
    }

    dot(x, y, p, dir, alpha, arrow) {
      const ctx = this.ctx, R = 9;
      ctx.save();
      ctx.globalAlpha = alpha;
      if (arrow) {
        this.shape(x, y, p.own, R - 1);
        ctx.lineWidth = 4; ctx.strokeStyle = INK; ctx.stroke();
        ctx.lineWidth = 2; ctx.strokeStyle = p.color; ctx.stroke();
        ctx.font = "700 12px system-ui, sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.lineWidth = 3; ctx.strokeStyle = INK; ctx.fillStyle = p.color;
        ctx.strokeText(`${p.slot + 1}${arrow}`, x, y + 1); ctx.fillText(`${p.slot + 1}${arrow}`, x, y + 1);
        ctx.restore();
        return;
      }
      if (dir) { // which way they look
        const [dx, dy] = dir, tip = R + 8, side = 5;
        ctx.beginPath();
        ctx.moveTo(x + dx * tip, y + dy * tip);
        ctx.lineTo(x + dx * (R + 1) - dy * side, y + dy * (R + 1) + dx * side);
        ctx.lineTo(x + dx * (R + 1) + dy * side, y + dy * (R + 1) - dx * side);
        ctx.closePath();
        ctx.fillStyle = p.color; ctx.lineWidth = 2; ctx.strokeStyle = INK; ctx.stroke(); ctx.fill();
      }
      this.shape(x, y, p.own, R);
      ctx.lineWidth = 4; ctx.strokeStyle = INK; ctx.stroke();
      ctx.fillStyle = p.color; ctx.fill();
      if (p.slot >= 0) {
        ctx.font = "700 11px system-ui, sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle"; ctx.fillStyle = INK;
        ctx.fillText(String(p.slot + 1), x, y + 0.5);
      }
      ctx.restore();
    }

    cross(x, y, color, alpha) {
      const ctx = this.ctx, d = 6;
      ctx.save();
      ctx.globalAlpha = alpha; ctx.lineCap = "round";
      for (const [w, c] of [[6, INK], [3, color]]) {
        ctx.lineWidth = w; ctx.strokeStyle = c;
        ctx.beginPath(); ctx.moveTo(x - d, y - d); ctx.lineTo(x + d, y + d); ctx.moveTo(x + d, y - d); ctx.lineTo(x - d, y + d); ctx.stroke();
      }
      ctx.restore();
    }

    defuser(x, y, color, label) {
      const ctx = this.ctx, r = 9;
      ctx.save();
      ctx.beginPath();
      for (let i = 0; i < 6; i++) { const a = Math.PI / 6 + i * Math.PI / 3; ctx[i ? "lineTo" : "moveTo"](x + r * Math.cos(a), y + r * Math.sin(a)); }
      ctx.closePath();
      ctx.fillStyle = INK; ctx.fill(); ctx.lineWidth = 3; ctx.strokeStyle = color; ctx.stroke();
      ctx.beginPath(); ctx.arc(x, y, 3, 0, Math.PI * 2); ctx.fillStyle = color; ctx.fill();
      if (label) {
        ctx.font = "600 10px system-ui, sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "top";
        ctx.lineWidth = 3; ctx.strokeStyle = INK; ctx.strokeText(label, x, y + r + 3); ctx.fillStyle = color; ctx.fillText(label, x, y + r + 3);
      }
      ctx.restore();
    }

    ring(x, y, color, t) {
      const ctx = this.ctx;
      ctx.save();
      ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.setLineDash([4, 3]);
      ctx.beginPath(); ctx.arc(x, y, 14 + 3 * Math.sin(t * 6), 0, Math.PI * 2); ctx.stroke();
      ctx.restore();
    }
  }

  window.R6Replay = {
    mount(element, opts) { return new Viewer(element, opts || {}); },
    _test: { posAt, lastAt, findMap, levelOf, inZone, calloutAt, readMatch, startRound, geometry, timeline, heatCount, heatPixels, facing, inPhase, key, readPrefs },
  };
})();
