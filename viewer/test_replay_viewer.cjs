// The replay viewer's reading of r6-dissect's positions, without a page: where a player is at a
// moment, which team is yours, the round's timeline, and what the heat maps count.
// Run: node viewer/test_replay_viewer.cjs (scripts/test_replay_view.py runs it too).
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

global.window = {};
require("./replay-viewer.js");
const T = window.R6Replay._test;
const maps = JSON.parse(fs.readFileSync(path.join(__dirname, "maps", "maps.json"), "utf8"));
const bank = maps.maps.find((m) => m.id === "bank");

// Bank's world -> image pixels, the other way: where to stand to be at a point of a floor image
const at = (fx, fy, z = 0) => {
  const [a, , c, , e, f] = bank.floors[T.levelOf(bank.cuts, z)].world;
  return [(fx * bank.w - c) / a, (fy * bank.h - f) / e, z];
};
const ATM = at(0.25, 0.14);            // inside the ATM callout on 1F
const track = (from, to, t0, t1, z = 0) => {  // walking from one point to another, 5 samples a second
  const out = [];
  for (let t = t0; t <= t1 + 1e-9; t += 0.2) {
    const f = (t - t0) / (t1 - t0 || 1);
    out.push([+t.toFixed(2), from[0] + (to[0] - from[0]) * f, from[1] + (to[1] - from[1]) * f, z, 90]);
  }
  return out;
};

function round(n, { score = [0, 0], winner = 0, roles = ["Defense", "Attack"], events } = {}) {
  const still = (p, z = 0) => track(p, p, 0, 60, z);
  return {
    roundNumber: n, map: { name: "BankY10" }, site: "1F Staff Room",
    teams: [0, 1].map((t) => ({ name: ["Ours", "Them"][t], role: roles[t], won: t === winner, startingScore: score[t],
      winCondition: t === winner ? "KilledOpponents" : undefined })),
    recordingPlayerID: 2,
    players: [["Bolt", 0, 2], ["Ace", 0, 1], ["Cole", 1, 3], ["Dash", 1, 4]].map(([username, teamIndex, id]) => ({ username, teamIndex, id, operator: { name: "Mira" } })),
    positions: {
      hz: 5, clock: [[0, 45], [45, 180], [50, 175]],
      players: [
        { username: "Bolt", teamIndex: 0, samples: still(ATM) },
        { username: "Ace", teamIndex: 0, samples: still(at(0.5, 0.5)) },
        { username: "Cole", teamIndex: 1, samples: still(ATM, 5) },            // on 2F, above the ATM
        { username: "Dash", teamIndex: 1, samples: track(at(0.6, 0.6), ATM, 0, 60) },
      ],
      events: events || [
        { t: 50, type: "Kill", username: "Ace", target: "Dash" },
        { t: 20, type: "Kill", username: "Cole", target: "Bolt" },
        { t: 55, type: "DefuserPlantComplete", username: "Dash" },
      ],
    },
  };
}

// --- where a player is at a moment
{
  const s = [[0, 0, 0, 0, 170], [1, 10, 0, 0, -170], [3, 10, 0, 0, -170]];
  assert.equal(T.lastAt(s, -1), -1);
  assert.equal(T.lastAt(s, 1), 1);
  assert.equal(T.posAt(s, -0.5), null, "nowhere before their first sample");
  assert.deepEqual(T.posAt(s, -0.2), [0, 0, 0, 170], "a moment before it, there already");
  const half = T.posAt(s, 0.5, 2);
  assert.deepEqual(half.slice(0, 3), [5, 0, 0], "glides between samples");
  assert.ok(Math.abs(half[3] - 180) < 1e-9, "turns the short way round, through 180, not back through 0");
  assert.deepEqual(T.posAt(s, 0.5, 0.3), [0, 0, 0, 170], "samples further apart than hold: stood still");
  assert.deepEqual(T.posAt(s, 9), [10, 0, 0, -170], "stays at the last sample");
}

// --- maps, floors and callouts
{
  assert.equal(T.findMap(maps, "BankY10"), bank);
  assert.equal(T.findMap(maps, "bank"), bank);
  assert.equal(T.findMap(maps, "Nowhere"), null);
  assert.deepEqual([-5, 0, 5].map((z) => T.levelOf(bank.cuts, z)), [0, 1, 2]);
  assert.ok(T.inZone([[[0, 0], [1, 0], [1, 1], [0, 1]]], 0.5, 0.5));
  assert.ok(!T.inZone([[[0, 0], [1, 0], [1, 1], [0, 1]]], 1.5, 0.5));
}

// --- a match: which team is yours, each player's number, the score going into each round
{
  const rounds = [round(0), round(1, { score: [1, 0], winner: 1 }), { ...round(2), positions: undefined }];
  const m = T.readMatch({ id: "m", data: { rounds } }, 0, maps, []);
  assert.equal(m.ours, 0, "the recorder's team (Bolt recorded it)");
  assert.equal(m.map, bank);
  assert.equal(m.rounds.length, 2, "rounds without positions are left out");
  assert.deepEqual(m.roster, [["Ace", "Bolt"], ["Cole", "Dash"]]);
  const r = m.rounds[1];
  assert.deepEqual(r.score, [1, 0]);
  assert.equal(r.winner, 1);
  assert.equal(r.wonBy, "elimination");
  assert.equal(r.action, 45, "the action phase starts when the clock jumps up");
  assert.deepEqual(r.events.map((e) => e.t), [20, 50, 55], "events in time order");
  assert.equal(r.players.find((p) => p.name === "Bolt").death, 20);
  assert.deepEqual(r.players.map((p) => p.name), ["Ace", "Bolt", "Cole", "Dash"], "your team first, by number");
  assert.equal(T.readMatch({ data: { rounds }, ours: 1 }, 0, maps, []).ours, 1, "told which team is yours");
  assert.equal(T.readMatch({ data: { rounds } }, 0, maps, ["THEM"]).ours, 1, "by your team's name");
  const late = T.readMatch({ data: { rounds: [2, 3, 4, 5, 6].map((n) => ({ ...round(n), place: n - 1 })) } }, 0, maps, []);
  assert.deepEqual(late.rounds.map((x) => x.n), [3, 4, 5, 6, 7], "named as the game numbers them");
  assert.equal(late.rounds[T.startRound(late, 2)].n, 4, "the Coach's round 2 of a replay begun in round 3");
  assert.equal(T.startRound(late, 9), 0, "a round it hasn't: the first");
  assert.equal(T.startRound(late, null), 0);
  assert.equal(m.rounds[T.startRound(m, 2)].n, 2, "a place from where it is, when the data doesn't say");
  const old = round(0);
  delete old.teams[0].startingScore;
  assert.equal(T.readMatch({ data: old }, 0, maps, []).rounds[0].score, null, "no score from replays without one");
}

// --- the round's timeline
{
  const m = T.readMatch({ data: { rounds: [round(0)] } }, 0, maps, []);
  const marks = T.timeline(m.rounds[0], m.ours);
  assert.deepEqual(marks.map((x) => [x.t, x.kind]), [[20, "kill-theirs"], [45, "action"], [50, "kill-ours"], [55, "plant"]]);
  assert.ok(marks.every((x) => x.f >= 0 && x.f <= 1));
  assert.equal(marks[0].label, "Cole ✕ Bolt");
  const theirs = T.timeline(m.rounds[0], 1);
  assert.equal(theirs[0].kind, "kill-ours", "from the other team's side, their kills are 'ours'");
}

// --- heat maps: time per callout and floor, the filters, and the marks
{
  const m = T.readMatch({ data: { rounds: [round(0), round(1, { roles: ["Attack", "Defense"] })] } }, 0, maps, []);
  const geo = T.geometry([m]);
  assert.ok(geo.calibrated);
  const all = { round: "all", side: "all", phase: "all", player: "all" };
  const us = (mm, team) => team === mm.ours, them = (mm, team) => team !== mm.ours;

  const ours = T.heatCount(geo, [m], all, us);
  assert.equal(ours.rounds, 2);
  assert.equal(ours.players, 2);
  // Bolt: ATM until killed at 20 s; Ace: 60 s somewhere else, each round
  const atm = ours.rows.find((r) => r.name === "ATM");
  assert.ok(atm && Math.abs(atm.sec - 2 * 20) < 1e-6, `20 s at ATM a round, got ${atm && atm.sec}`);
  assert.equal(atm.rounds, 2, "someone was at ATM in both rounds");
  assert.equal(T.heatCount(geo, [m], { ...all, round: 2 }, us).rows.find((r) => r.name === "ATM").rounds, 1);
  assert.ok(Math.abs(ours.total - 2 * 80) < 1e-6);
  assert.deepEqual(ours.perFloor.map(Math.round), [0, 160, 0]);
  assert.equal(ours.grids.length, 3);

  const prep = T.heatCount(geo, [m], { ...all, phase: "prep" }, us);
  assert.ok(Math.abs(prep.total - 2 * (20 + 45)) < 1e-6, "the preparation phase: until the action starts at 45 s");
  const action = T.heatCount(geo, [m], { ...all, phase: "action" }, us);
  assert.ok(Math.abs(action.total - 2 * 15) < 1e-6, "the action phase: Ace's last 15 s (Bolt is dead by then)");

  const defending = T.heatCount(geo, [m], { ...all, side: "Defense" }, us);
  assert.equal(defending.rounds, 1, "only the round they defended");
  assert.equal(T.heatCount(geo, [m], { ...all, round: 2 }, us).rounds, 1, "one round (numbered from 1)");
  const bolt = T.heatCount(geo, [m], { ...all, player: "Bolt" }, us);
  assert.equal(bolt.players, 1);

  const theirs = T.heatCount(geo, [m], all, them);
  assert.deepEqual(theirs.perFloor.map((v) => v > 0), [false, true, true], "Cole's 2F time is on 2F");
  const passed = theirs.rows.find((r) => r.name === "Open");
  assert.ok(passed && passed.sec > 0 && passed.rounds === 0, "walking through a callout isn't being there");
  assert.equal(theirs.rows.find((r) => r.name === "Tellers").rounds, 2);
  const kinds = (h) => h.marks.map((x) => `${x.kind}:${x.who}`).sort();
  assert.deepEqual(kinds(theirs), ["death:Dash", "death:Dash", "kill:Cole", "kill:Cole", "plant:Dash", "plant:Dash"]);
  const kill = theirs.marks.find((x) => x.kind === "kill");
  assert.equal(kill.floor, 2);
  assert.equal(kill.where, "", "no callout named where there's none");
  assert.equal(kill.other, "Bolt");
  assert.ok(theirs.marks.find((x) => x.kind === "plant").where, "the plant is named by its callout");
  assert.deepEqual(kinds(T.heatCount(geo, [m], { ...all, phase: "prep" }, them)), ["kill:Cole", "kill:Cole"], "marks keep to the phase");
  assert.deepEqual(kinds(ours), ["death:Bolt", "death:Bolt", "kill:Ace", "kill:Ace"]);
  // the round's first fight: Cole killed Bolt first, Ace killed Dash later
  const firsts = (h) => h.marks.filter((x) => x.first).map((x) => `${x.kind}:${x.who}`).sort();
  assert.deepEqual(firsts(theirs), ["kill:Cole", "kill:Cole"]);
  assert.deepEqual(firsts(ours), ["death:Bolt", "death:Bolt"], "your team lost the first fight");
  assert.equal(ours.marks.find((x) => x.kind === "death").other, "Cole", "a death says who killed them");
}

// --- a teamkill: shown as one, but not a kill of theirs, nor the round's first fight
{
  const events = [
    { t: 10, type: "Kill", username: "Ace", target: "Bolt" },   // Ace's own teammate
    { t: 30, type: "Kill", username: "Ace", target: "Cole" },
  ];
  const m = T.readMatch({ data: { rounds: [round(0, { events })] } }, 0, maps, []);
  const r = m.rounds[0];
  assert.deepEqual(r.events.map((e) => !!e.teamkill), [true, false]);
  assert.equal(r.players.find((p) => p.name === "Bolt").death, 10, "still dead");
  const tk = T.timeline(r, m.ours).find((x) => x.t === 10);
  assert.equal(tk.kind, "kill", "neither team's kill");
  assert.equal(tk.label, "Ace ✕ Bolt (teamkill)");
  const h = T.heatCount(T.geometry([m]), [m], { round: "all", side: "all", phase: "all", player: "all" }, (mm, team) => team === mm.ours);
  assert.deepEqual(h.marks.map((x) => `${x.kind}:${x.who}:${x.first}`).sort(), ["death:Bolt:false", "kill:Ace:true"]);
  const self = T.readMatch({ data: round(0, { events: [{ t: 5, type: "Kill", username: "Cole", target: "Cole" }] }) }, 0, maps, []);
  assert.ok(self.rounds[0].events[0].teamkill, "killing themselves isn't a kill either");
}

// --- a death with no killer (a fall, their own explosive): dead all the same
{
  const events = [{ t: 12, type: "Death", username: "Dash" }, { t: 30, type: "Kill", username: "Ace", target: "Cole" }];
  const m = T.readMatch({ data: { rounds: [round(0, { events })] } }, 0, maps, []);
  const r = m.rounds[0];
  assert.equal(r.players.find((p) => p.name === "Dash").death, 12);
  const mark = T.timeline(r, m.ours).find((x) => x.t === 12);
  assert.deepEqual([mark.kind, mark.label], ["kill", "Dash died"]);
  const h = T.heatCount(T.geometry([m]), [m], { round: "all", side: "all", phase: "all", player: "all" }, (mm, team) => team !== mm.ours);
  const death = h.marks.find((x) => x.who === "Dash");
  assert.deepEqual([death.kind, death.other, death.first], ["death", "", false]);
}

// --- names are the replay's: one that's also a JavaScript property is just a name
{
  const r = round(0, { events: [] });
  r.players[3].username = r.positions.players[3].username = "constructor";
  const p = T.readMatch({ data: r }, 0, maps, []).rounds[0].players.find((x) => x.name === "constructor");
  assert.equal(p.op, "Mira");
  assert.equal(p.death, null, "alive");
}

// --- a floor's heat picture: nobody there is no picture; the busiest cells are the ramp's last colour
{
  const W = 20, H = 20, stops = [[0, 0, 0], [100, 50, 0], [200, 100, 50]], other = [[0, 0, 0], [0, 0, 100], [0, 0, 200]];
  assert.equal(T.heatPixels(new Float32Array(W * H), W, H, stops), null);
  const grid = new Float32Array(W * H);
  grid[10 * W + 10] = 50;                 // a long time on one spot
  grid[2 * W + 2] = 0.01;                 // a moment far off: too faint to colour
  const px = T.heatPixels(grid, W, H, stops), at = (x, y) => Array.from(px.slice((y * W + x) * 4, (y * W + x) * 4 + 4));
  assert.equal(px.length, W * H * 4);
  assert.deepEqual(at(10, 10), [200, 100, 50, Math.round(255 * 0.92)]);
  assert.equal(at(2, 2)[3], 0);
  assert.equal(at(0, 19)[3], 0);
  const g2 = new Float32Array(W * H); g2[10 * W + 10] = 50;
  assert.deepEqual(Array.from(T.heatPixels(g2, W, H, other).slice((10 * W + 10) * 4, (10 * W + 10) * 4 + 3)), [0, 0, 200]);
}

// --- which way a player looks on the image: yaw 0 along the world's +X; images have y going down
{
  const world = [2, 0, 0, 0, -2, 0];
  const near = (got, want) => got.forEach((v, i) => assert.ok(Math.abs(v - want[i]) < 1e-9, `${got} != ${want}`));
  near(T.facing(world, 0), [1, 0]);
  near(T.facing(world, 90), [0, -1]);
  near(T.facing(world, 180), [-1, 0]);
  near(T.facing([0, 0, 0, 0, 0, 0], 45), [0, 0]);  // a degenerate map: no direction, not NaN
}

// --- the settings kept from last time: only ones the viewer still has
{
  assert.deepEqual(T.readPrefs({ speed: 4, trail: "full", labels: true }), { speed: 4, trail: "full", labels: true });
  assert.deepEqual(T.readPrefs({ speed: 3, trail: "30", labels: "yes", other: 1 }), {});
  assert.deepEqual(T.readPrefs(null), {});
  assert.deepEqual(T.readPrefs("4"), {});
}

// --- a map that isn't lined up: a grid around where everyone went, only the floors they were on
{
  const r = round(0);
  r.map = { name: "Nowhere" };
  const m = T.readMatch({ data: r }, 0, maps, []);
  assert.equal(m.map, null);
  const geo = T.geometry([m]);
  assert.ok(!geo.calibrated);
  assert.deepEqual(geo.floors.map((f) => !f.hidden), [false, true, true, false], "1F and 2F (z 0 and 5)");
  const h = T.heatCount(geo, [m], { round: "all", side: "all", phase: "all", player: "all" }, () => true);
  assert.deepEqual(h.rows, [], "nothing named off the floor plans");
  assert.ok(h.elsewhere > 0);
}

console.log("Replay viewer checks passed.");
