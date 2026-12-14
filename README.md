# r6-dissect
[![](https://discordapp.com/api/guilds/936737628756271114/widget.png?style=shield)](https://discord.gg/XdEXWQZZAa)
[![Go Reference](https://pkg.go.dev/badge/github.com/redraskal/r6-dissect.svg)](https://pkg.go.dev/github.com/redraskal/r6-dissect)

Match Replay API/CLI for Rainbow Six: Siege's Dissect (.rec) format.

**This is a work in progress. The data format is subject to change until a stable version is released.**

Download the latest version here: https://github.com/redraskal/r6-dissect/releases

## Pro League-style match stats

**[`scripts/`](scripts/README.md)** turns a match replay (a `.zip` of the
match folder, the folder, or its `.rec` files) into an R6 Pro League-style
scoreboard with 12 columns per player: EPS, KD (+/-), Entry, KOST, KPR, HS,
SRV, Clutches, Multikills, Objectives, Dead for trade kill, and Trade kills.
It runs as a website, an installable Windows app, or a command-line tool:

```bash
go build -o r6-dissect.exe .          # `go build` on macOS/Linux
python -m venv .venv
.venv\Scripts\python -m pip install -r scripts\requirements.txt
.venv\Scripts\python scripts\app.py
```

There's also a **browser edition** ([browser/](browser/README.md)): one HTML
page that reads a match's replays right in the browser, with nothing to install
and nothing uploaded.

See [scripts/README.md](scripts/README.md) for details, including how to
publish the website (Streamlit Community Cloud) and the Windows app (GitHub
Releases).

Use it on more than one PC? **Sync & devices** keeps one library of matches on
all of them through a folder in your own OneDrive, Google Drive, Dropbox or
iCloud (any email or account works), a network folder or a USB stick: no
account with us, and nothing sent to us. Every library file is encrypted
(AES-256-GCM) with a sync passphrase only you know, so your cloud drive holds
nothing it can read
([how it works](scripts/README.md#sync--devices-one-library-on-every-pc)).

The matches you confirm go into a local stats database, with only the
players you pick in each one (a stranger on your team in Ranked never counts as
your teammate), so the app adds match history, operator and team analytics
(build a team from the players you queue with, and every match of theirs in your
replays is found: add them all in one click, or look through them and pick), plain-English questions about
your trends ("What's my best map?"), and an opt-in season tracker. Tell it where
your team competes: any [Liquipedia](https://liquipedia.net/rainbowsix) event from
S- to D-Tier, a NECC division, or a league of your own (see
[Leagues and tournaments](scripts/README.md#leagues-and-tournaments)).
Say what each match was (game day, scrim, practice, ranked or a name of your
own), its stage (play-ins, Swiss stage, playoffs, finals...) and the league or
tournament it was for, then look at your team's whole season by day, stage,
tournament or opponent, or filter it to one in a click. Team boards keep the
questions, charts and scouting your team uses on one page of its own.

A React/R3F web client and Unity Windows client now share the local FastAPI
service and SQLite season database. See [web/README.md](web/README.md) and
[unity/README.md](unity/README.md) for setup. The existing packaged Windows app
remains the verified release until a licensed Unity build is available.

R6 Match Stats is an unofficial fan project and isn't endorsed by Ubisoft. See
[its notes on Ubisoft's terms](scripts/README.md#ubisofts-terms).

## Current Features
- Match Info (Game version, map, gamemode, match type, teams, players)
- Match Feedback (Kills, headshots, objective locates, defuser plants/disables, BattlEye bans, DCs)
- Player positions during each round (Y11 replays, `--positions`)
- JSON or Excel output

## Planned Features
- UI alternative
- Track bullet hits/misses
- Track other player statistics

### See roadmap at https://github.com/users/redraskal/projects/1.

## CLI Usage
Print a match overview by specifying a match folder or .rec file:
```bash
r6-dissect --info Match-2023-03-13_23-23-58-199
# or
r6-dissect --info Match-2023-03-13_23-23-58-199-R01.rec
```
```
5:20PM INF Version:          Y8S1/7422506
5:20PM INF Recording Player: redraskal [1f63af29-7ebe-48e7-b570-e820632d9565]
5:20PM INF Match ID:         d74d2685-193f-4fee-831f-41f8c7792250
5:20PM INF Timestamp:        2023-03-13 13:00:08 -0500 CDT
5:20PM INF Match Type:       QuickMatch
5:20PM INF Game Mode:        Bomb
5:20PM INF Map:              House
```
You can export round stats to a JSON file:
```bash
r6-dissect Match-2023-03-13_23-23-58-199-R01.rec -o round.json
```
Example:
```json
{
  "gameVersion": "Y8S1",
  "codeVersion": 7422506,
  "timestamp": "2023-03-13T23:25:46Z",
  "matchType": {
    "name": "Ranked",
    "id": 2
  },
  "map": {
    "name": "Villa",
    "id": 88107330328
  },
  "site": "2F Aviator Room, 2F Games Room",
  "recordingPlayerID": 15451868541914624436,
  "recordingProfileID": "1f63af29-7ebe-48e7-b570-e820632d9565",
  "additionalTags": "423855620",
  "gamemode": {
    "name": "Bomb",
    "id": 327933806
  },
...
  "teams": [
    {
      "name": "YOUR TEAM",
      "score": 1,
      "won": true,
      "winCondition": "KilledOpponents",
      "role": "Attack"
    },
    {
      "name": "OPPONENTS",
      "score": 0,
      "won": false,
      "role": "Defense"
    }
  ],
  "players": [
    {
      "id": 1830934665040226621,
      "profileID": "f33396d4-714b-442d-b110-9237e291cc71",
      "username": "IanFiftyForty",
      "teamIndex": 1,
      "operator": {
        "name": "Oryx",
        "id": 104189664155
      },
      "heroName": 243632506966,
      "alliance": 0,
      "roleImage": 104189664090,
      "roleName": "ORYX",
      "rolePortrait": 258649622576
    },
...
  "matchFeedback": [
    {
      "type": "Other",
      "time": "2:59",
      "timeInSeconds": 179,
      "message": "Friendly Fire is now active"
    },
    {
      "type": "Kill",
      "username": "ReithYT",
      "target": "Ambatakum.",
      "headshot": false,
      "time": "1:51",
      "timeInSeconds": 111
    },
...
```
Or the entire match:
```bash
r6-dissect Match-2023-03-13_23-23-58-199 -o match.json
```
Export an Excel spreadsheet by swapping .json with .xlsx.
```bash
r6-dissect Match-2023-03-13_23-23-58-199-R01 -o match.xlsx
```
Add `--positions` to also export where every player was during each round, five times a second
(Y11 replays only; older ones get a warning instead). Each round then has a `positions` object:
```json
"positions": {
  "hz": 5,
  "clock": [[0, 44], [0.93, 43], ...],
  "players": [
    { "username": "...", "teamIndex": 0, "samples": [[0.2, -66.8, 1.0, -3.8, 92.5], ...] }
  ],
  "events": [{ "t": 138.18, "type": "Kill", "username": "...", "target": "..." }]
}
```
A sample is `[seconds, x, y, z, yaw]`: seconds since the preparation phase began, metres in the
map's own axes with z up, and the facing in degrees (0 = +x, 90 = +y). `clock` is the round timer
at each change. A killed player's samples end at the kill. Reading positions uses the replay
format work of [r6-rec-reverse](https://github.com/SorrowXXX/r6-rec-reverse) (MIT), in
`dissect/recformat`.
```bash
r6-dissect Match-2023-03-13_23-23-58-199 --positions -o match.json
```
Output JSON to the console (stdout) with the following syntax:
```bash
# entire match
r6-dissect Match-2023-03-13_23-23-58-199-R01
# or single round
r6-dissect Match-2023-03-13_23-23-58-199-R01/Match-2023-03-13_23-23-58-199-R01.rec
```

See example outputs in [/examples](https://github.com/redraskal/r6-dissect/tree/main/examples).

## Importing a .rec file
```go
package main

import (
	"log"
	"os"

	"github.com/redraskal/r6-dissect/dissect"
)

func main() {
	f, err := os.Open("Match-2023-03-13_23-23-58-199-R01.rec")
	if err != nil {
		log.Fatal(err)
	}
	defer f.Close()
	r, err := dissect.NewReader(f)
	if err != nil {
		log.Fatal(err)
	}
	// Use r.ReadPartial() for faster reads with less data (designed to fill in data gaps in the header)
	// dissect.Ok(err) returns true if the error only pertains to EOF (read was successful)
	if err := r.Read(); !dissect.Ok(err) {
		log.Fatal(err)
	}
	print(r.Header.GameVersion) // Y8S1
}
```

## Code signing policy

Free code signing for the Windows app is provided by [SignPath.io](https://about.signpath.io/),
certificate by [SignPath Foundation](https://signpath.org/) (applied for; until it's approved,
releases are unsigned and Windows SmartScreen warns about them).

Only the R6 Match Stats Windows app's own files are signed: `R6MatchStats.exe`, `r6-dissect.exe`,
and the installer and uninstaller. They are built from this repository's source by the
**Windows app** GitHub Actions workflow (`.github/workflows/windows-app.yaml`) on GitHub's hosted
runners, never on a personal computer, and only builds of a published release are signed.

Team roles:

- Committers and reviewers: [julio208920](https://github.com/julio208920)
- Approvers: [julio208920](https://github.com/julio208920)

Every signing request is approved by hand. Changes from other contributors are reviewed before
they are merged, and the release workflow's tests and Microsoft Defender scan must pass before
anything is published.

## Privacy

R6 Match Stats doesn't collect or send any personal data, usage statistics or telemetry, and it has
no accounts, server of its own or ads. Your replays and stats stay on your computer, where nobody else,
the developers included, can see them (see [Safety](scripts/README.md#safety)). The app connects to
other systems only for these, all listed in the app on **App > Privacy & offline**:

- **Updates:** when the Windows app opens (at most once an hour), and on the **Get the Windows app**
  page, it asks GitHub's API for the latest release.
- **Team rosters:** once a day when the Windows app starts, it downloads the published NECC roster
  list from this repository on GitHub (`raw.githubusercontent.com`).
- **Logos:** a team logo saved as a web address loads from that address, as on any web page. The
  app's fonts come with it, so pages load none from another site.
- **Events and the NECC feed:** only when you click **Check Liquipedia** or **Sync NECC feed** on
  League & Team, it reads the public event list from [Liquipedia](https://liquipedia.net/rainbowsix)
  or the configured school feed.
- **Reports:** only when you click **Send** on a question you report, your browser opens GitHub's
  new-issue page with it filled in, for you to read and change before you send it.

Those sites see the request as any website would (your IP address, and the app's name and version).
Nothing about you is sent. **Offline mode**, on the same page, stops every one of them, and the app
works the same from your replays. The app's window talks to its own server on your computer
(`127.0.0.1`), which isn't reachable from other machines, and Streamlit's usage statistics are
turned off. **Sync & devices** only reads and writes a folder you pick on your own PC; if that folder
is in a cloud drive, the drive's own app carries it to your other PCs, under your account.
Everything it writes there is encrypted with a passphrase only you know, so the cloud
provider, anyone who gets into the folder and the developers see only ciphertext.

The developers don't run any server, and nothing in the app needs one. The browser edition's
shared team workspace works only with a server a team deploys for itself, and even then it's
end-to-end encrypted: the browser encrypts the team's data with a key from its PIN before
sending it, so the server and whoever runs it can't read a team's email, name, players or
matches (see [Shared team workspace](#shared-team-workspace-do-it-yourself)). It keeps no
request logs.

#
I would like to thank [stnokott](https://github.com/stnokott) for their work on r6-dissect, along with [draguve](https://github.com/draguve) & other contributors at [draguve/R6-Replays](https://github.com/draguve/R6-Replays) for their additional reverse engineering work.


## Shared team workspace (do it yourself)

The developers don't host a team server. To share a workspace online in the browser edition, a
team deploys its own copy of `team-server/` on its own free Cloudflare account
([how](team-server/README.md#deployment)) and everyone types that server's address in Team
hub. To share with no server at all, use the Windows app's **Sync & devices** with a folder the
team shares in a cloud drive: it's encrypted with the team's sync passphrase.

A captain creates a team workspace with any email address (school, personal or work: no
school or league tie is needed) and shares that team email and its PIN privately. Everyone
signed in with both sees the same team data. Only the email's format is checked, and nothing
is sent to it. The workspace is **end-to-end encrypted** in the browser before it is saved:
the server, whoever runs it and the developers hold only a scrambled copy and a hash of the
team email, never the address, team name, players, matches, PIN or recovery code, and a team
can delete its copy from the server at any time. A workspace made before encryption moves
over once with its old email and PIN, and the server's readable copy is deleted. The server
uses persistent Cloudflare D1 storage and limits a shared workspace to 1.9 MB once compressed
and encrypted. Export backups and refresh to load teammates' changes. Desktop password-login
workspaces remain separate. See [deployment and limits](team-server/README.md).
