# R6 Match Stats in the browser

The browser edition is R6 Match Stats as one HTML page: open it in any browser, drop a match's
`.rec` files, its folder or a `.zip`, and get the same Pro League-style scoreboards, matchups and
round-by-round breakdown as the Windows app. It also has the League & Team picker (Liquipedia's
S- to D-Tier events, NECC's divisions, or a league of your own), a separate twelve-match demo season, saved Match History, Ask, Players, Charts, Team Analytics, Operator Analytics, Replays, Season Tracker, Match day, and Team Theme.

Nothing is uploaded anywhere. The replay is read inside the browser tab by
[r6-dissect](../dissect) compiled to WebAssembly (`wasm/main.go`), and the stats come from the
app's own `scripts/parser.py` and `scripts/metrics_engine.py` running in
[Pyodide](https://pyodide.org) (Python for the browser) through `bridge.py`, so the numbers
match the Windows app exactly.

Each release attaches it as **R6MatchStats-Browser.html** (built by `desktop/build.ps1`, with
the Windows app, and listed in the release's SHA256SUMS.txt), and the app's **Get the Windows
app** page links to it.

## Build it

With Go 1.23 or newer and the app's Python environment:

```bash
.venv\Scripts\python browser\build.py
```

That writes `browser/dist/`:

- `R6MatchStats.html`: the whole app in one file (about 15 MB) to double-click or send to
  someone. The parser, the stats code, the event lists, the demo match and the fonts are inside it; only
  Python itself loads from jsDelivr, once, so the first replay needs an internet connection.
- `share/`: the same page for hosts that only serve a page's own files. Pass
  `--pyodide <folder>` with Pyodide 0.27.7's core files (`pyodide.js`, `pyodide.asm.js`,
  `pyodide.asm.wasm`, `python_stdlib.zip`, `pyodide-lock.json`, and the SQLite wheel listed in `build.py`, from
  `https://cdn.jsdelivr.net/pyodide/v0.27.7/full/`) to put them next to it. Add the `tzdata` wheel it also lists
  so Match day's calendar file knows time zones; without it, match times stay at their clock time.

The build compiles the parser (`browser/r6-dissect.wasm`) the first time, and again whenever
`dissect/` has changed. Rebuild after updating the Liquipedia snapshot or
NECC's divisions, since the page carries a copy of both.

## Limits

- Python takes a few seconds to start the first time a replay is opened, then stays loaded.
- A browser tab holds a few hundred MB, plenty for one match; open one match folder at a time.
- Zip files are opened by the page itself, with nothing to download: files stored as they are or deflated (what
  Windows, 7-Zip and macOS make), up to 4 GB. Password-protected zips aren't read; unzip them first.
- Confirmed matches and selected players are saved in IndexedDB on this device. Export/import a workspace JSON backup to move them between browsers. Demo matches never enter your saved workspace.
- **Download Excel** under a match's report saves its scoreboard, rounds and each player's rounds as a workbook, and **Download the season as Excel** on Match History saves every confirmed match's tables, the same sheets as the Windows app's Export & share. They're made in the page: nothing is uploaded. A gamertag that starts like a formula stays text in the workbook and in every CSV.
- **Ask** answers with the Windows app's assistant: questions about your stats with their table and CSV, an analysis of a player or your team, what a stat means, when your next Match day fixture is, and how to do something in the app, with buttons to the tab it means (Players opens on the players it was about) and questions to ask next. A chart you ask for ("pie of the operators I play") is drawn right there as Charts draws it, with **Change it on Charts** to keep going. "This week" and "tonight" are your own clock's. It changes nothing by itself: "open my last match" gives a button, and what only the Windows app does (marking a match as a scrim, goals, notes) it says so. **Report** opens GitHub's new-issue page with your question filled in, in a new tab, for you to edit and send yourself; your stats aren't in it.
- **Players** shows the Windows app's profile of each player whose stats you keep (headline numbers, form, attack and defense, personal bests and streaks, maps, operators and opponents), or two players side by side with their record together and against each other. **Excel workbook** saves the profile's tables, **Player card (.png)** draws it as the Windows app's card in your Team Theme's color, and **Copy for Discord** gives its numbers and best maps as one message.
- **Charts** draws a chart you ask for in plain English ("My K/D over time", "Win rate by map", "Heatmap of win rate by map and side"), read and worked out by the Windows app's chart engine: lines, bars, stacked bars, a scatter of two stats, a histogram, a box plot or a heatmap, with the numbers under it. Point at it (or tap) to read each value. "This week" and "this month" are your own clock's. **Picture (.png)** saves the chart to post, **Excel workbook** and **CSV** its numbers, and **Copy for Discord** what it shows with its numbers as one message.
- Native window docking and automatic replay-folder discovery remain desktop integrations; browser uploads provide the same analysis.
- Seasons can include the same confirmed match independently without double counting.

## Replays

Opening a match on the Dashboard also reads where every player went (Year 11 replays and newer),
and **Replays** plays its rounds back on the map with the same viewer as the Windows app
(`viewer/replay-viewer.js`, built into the page with the maps): every player a dot leaving a
dotted trail, with kills, deaths and the plant; each round's full trails; and heat maps by side,
round and player with the time spent at each callout. It holds the matches opened this visit
(the last 10), so heat maps can cover several; they aren't saved, so open a match again after
reloading the page. Bank, Clubhouse, Fortress, Kafe, Nighthaven and Villa are drawn on their floor
plans, and other maps on a 5 m grid (see [viewer/README.md](../viewer/README.md)).

## Match-day planning

The full-width layout includes a responsive companion rail and a **Match day** page. Fixtures and their time-zone labels, availability and prep notes are entered manually; the demo season displays labeled examples. Turn off the companion panels for a statistics-only view. Planning data is saved on this device in the same IndexedDB workspace, included in workspace backups, and can also be exported/restored as match-day JSON compatible with the desktop app. **Scout an opponent** shows the desktop app's scouting report (your next opponents first): the map veto plan for your team, every meeting, the maps and the players, with the tables as an Excel workbook or a Discord message, and the veto plan as a picture to post. **Add to calendar (.ics)** and **Post the plan** make the same calendar file and team-chat message as the desktop app, the plan with the scouted map veto.

## Shared team workspace (your team's own server)

Team hub supports portable member profiles and an optional team server that a team deploys
itself from `team-server/`, on its own free Cloudflare account. The developers don't run one. A captain creates a workspace with any email address (school,
personal or work) and privately shares that team email and the PIN; both open the same
shared browser workspace. The email is a format check only, and email alone never reveals
the PIN.

Shared workspaces are **end-to-end encrypted** (`team_crypto.js`): this page encrypts the
team name, matches, players, rosters and plans before saving, and the server, whoever runs it
and the developers can't read any of it. It keeps a scrambled copy and a hash of the team
email, never the address, PIN or recovery code. A team can delete its shared copy from the
server in Team hub. A workspace made before encryption opens once under **Move a workspace
made before encryption**, which encrypts it, deletes the server's readable copy and gives
the team a new PIN and recovery code.

Personal, shared and demo workspaces are separate. Shared saves use optimistic revisions;
refresh explicitly to see teammates' changes. A remembered login keeps a revocable 12-hour
session and the team key on this device until then, never the PIN. Workspace exports exclude
credentials and include profiles, confirmed-player choices, seasons and planning. A shared
workspace holds up to 1.9 MB once compressed and encrypted, and is not a replacement for
desktop/Streamlit login yet. See the service README for the full design, deployment, testing
and remaining integration work.
