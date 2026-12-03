/* The Replays section: every round of the matches opened this visit played back on the map (each
   player a dot leaving a trail), their full-round trails, and heat maps across them, drawn by the
   replay viewer (viewer/replay-viewer.js). The Dashboard reads where everyone went along with the
   match's stats and hands it over ("r6replay"). Nothing is saved: the matches stay here until the
   page is closed. */
(() => {
  "use strict";
  const R6 = window.R6, $ = (id) => document.getElementById(id);
  const MAX = 10;  // matches kept for this visit, newest first (each is a few MB once read)
  const assets = R6.replayViewer || { maps: { maps: [] }, images: {}, operatorNames: {} };
  const matches = [];
  let viewer = null, stale = true;

  // a map's name as the viewer compares them: "BankY10" and "bank" are the same map
  const mapKey = (name) => String(name || "").replace(/Y\d+(S\d+)?$/i, "").toLowerCase().replace(/[^a-z0-9]/g, "");
  const lined = new Set((assets.maps.maps || []).filter((m) => m.world)
    .flatMap((m) => [m.id, m.name, ...(m.aliases || [])].map(mapKey)));

  // as the Windows app names operators: "SolidSnake" -> "Solid Snake", "Jager" -> "Jäger"; one newer
  // than the parser ("Operator(4567...)") goes by the name the replay gives the player's role
  function operator(p) {
    const name = String(p.operator?.name ?? p.operator ?? "");
    const role = typeof p.roleName === "string" ? p.roleName.trim() : "";
    if (name.startsWith("Operator(") && role && /^[\x20-\x7e]+$/.test(role)) {
      return role.toLowerCase().replace(/(^|[^a-z])([a-z])/g, (_, a, b) => a + b.toUpperCase());
    }
    return assets.operatorNames[name] || name.replace(/([a-z])([A-Z])/g, "$1 $2");
  }

  // only what the viewer draws, so ten matches stay small
  function slim(rounds) {
    return rounds.filter((r) => r && r.positions && typeof r.positions === "object").map((r) => ({
      map: { name: r.map?.name ?? r.map ?? "" }, site: r.site, roundNumber: r.roundNumber, teams: r.teams,
      recordingPlayerID: r.recordingPlayerID, positions: r.positions,
      players: (r.players || []).map((p) => ({ id: p.id, username: p.username, teamIndex: p.teamIndex, operator: { name: operator(p) } })),
    }));
  }

  function mapNote() {
    const grid = [...new Set(matches.flatMap((m) => m.data.rounds.map((r) => r.map.name))
      .filter((n) => n && !lined.has(mapKey(n))).map((n) => n.replace(/Y\d+(S\d+)?$/i, "")))].sort();
    if (!grid.length) return "";
    return `${grid.join(", ")} ${grid.length === 1 ? "isn't" : "aren't"} lined up with ${grid.length === 1 ? "its" : "their"} floor plans yet, so ${grid.length === 1 ? "it's" : "they're"} drawn on a 5 m grid. Bank is lined up; each other map needs one Year 11 replay played on it (see viewer/README.md).`;
  }

  function render() {
    stale = false;
    const box = $("replays-content");
    viewer?.pause();
    viewer = null;
    if (!window.R6Replay) {
      box.innerHTML = '<p class="notice err">The replay viewer is missing from this copy of the page. Download the page again.</p>';
      return;
    }
    if (!matches.length) {
      box.innerHTML = '<p class="notice">Open a match on the <b>Dashboard</b> to play its rounds back here: every player a dot on the map leaving a trail, '
        + "each round's full trails, and heat maps across the matches you open. Rounds are played back from Year 11 replays and newer.</p>"
        + '<p><button class="btn primary" type="button" id="replays-go">Go to the Dashboard</button></p>';
      $("replays-go").addEventListener("click", () => $("tab-report").click());
      return;
    }
    box.innerHTML = `<p class="dim replays-intro">The matches you've opened this visit, newest first (the last ${MAX}). `
      + "They aren't saved: after reloading the page, open a match on the Dashboard again.</p><div></div><p class=\"dim replays-note\"></p>";
    const [, host, note] = box.children;
    note.textContent = mapNote();
    note.hidden = !note.textContent;
    viewer = window.R6Replay.mount(host, { maps: assets.maps, images: assets.images, matches, view: render.view || "replay",
      stageHeight: "min(72vh, 720px)" });
    host.addEventListener("click", (e) => { const v = e.target.closest?.("[data-view]"); if (v) render.view = v.dataset.view; });
  }

  document.addEventListener("r6replay", (e) => {
    const { key, label, rounds } = e.detail || {};
    const data = { rounds: slim(Array.isArray(rounds) ? rounds : []) };
    if (!key || !data.rounds.length) return;
    const was = matches.findIndex((m) => m.id === key);
    if (was >= 0) matches.splice(was, 1);
    matches.unshift({ id: key, label, data });
    matches.length = Math.min(matches.length, MAX);
    stale = true;
    if (!$("replays").hidden) render();
  });
  document.addEventListener("r6tab", (e) => {
    if (e.detail === "replays") { if (stale) render(); } else viewer?.pause();
  });
  if (!$("replays").hidden) render();  // the page opened on this section
  window.R6Replays = { slim, operator, mapKey };  // for tests
})();
