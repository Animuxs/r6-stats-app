"""
assistant_knowledge.py
======================
What the assistant and the Ask page know besides your stats: how to use each part of the app, what
each stat means, and what to do about a weak one. Each entry has the words that bring it up; the
entry whose words match a question best wins (knowledge_answer). It's all plain text on this PC.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ask_engine import fold


@dataclass(frozen=True)
class Topic:
    key: str
    title: str
    words: tuple[str, ...]          # phrases that bring it up, matched as whole words
    text: str                       # the answer, in Markdown
    page: str | None = None         # the tab it's about (a key of tab.PAGES), for a link
    follow_ups: tuple[str, ...] = field(default_factory=tuple)


# ------------------------------------------------------------------ the app --

GUIDE: list[Topic] = [
    Topic("load", "Adding your matches",
          ("load replays", "load a replay", "load my replays", "add matches", "add a match", "add my matches",
           "import", "upload", "get started", "getting started", "start", "first time", "set up", "setup",
           "no matches", "where do i begin", "how do i begin", "open a match", "open a replay", "confirm",
           "add my teammates", "add teammates", "add a player", "add players", "add my team"),
          "Matches get into your stats from the **Dashboard**:\n"
          "1. Open a match: the Windows app finds Siege's replay folder by itself; on the website, upload a "
          "match's replay folder (zipped) or its `.rec` files.\n"
          "2. Check the scoreboard, then press **Confirm match and players** and tick the players whose stats "
          "to keep. Strangers from Ranked aren't counted unless you tick them.\n\n"
          "After that the match shows up on Ask, Match History, Team Analytics and the rest. No replays "
          "handy? Try the **demo season** from the sidebar.",
          "dashboard", ("Where are my replays?", "What's the demo season?")),
    Topic("replays", "Where Siege keeps replays",
          ("where are my replays", "replay folder", "matchreplay", "find my replays", "replays folder",
           "where are replays", "rec files", "rec file", "no replays", "match replay"),
          "Siege saves each match in a **MatchReplay** folder inside the game's install folder, one folder per "
          "match:\n"
          "- Steam: `C:\\Program Files (x86)\\Steam\\steamapps\\common\\Tom Clancy's Rainbow Six Siege\\"
          "MatchReplay`\n"
          "- Ubisoft Connect: `C:\\Program Files (x86)\\Ubisoft\\Ubisoft Game Launcher\\games\\"
          "Tom Clancy's Rainbow Six Siege\\MatchReplay`\n\n"
          "None there? Turn on **Match Replay** in the game's options and play a match.",
          "download", ("How do I add my matches?",)),
    Topic("dashboard", "The Dashboard",
          ("dashboard", "scoreboard", "match report", "round by round", "json", "export this match",
           "scoreboard image", "share a scoreboard", "download the scoreboard"),
          "The **Dashboard** shows one match: a pro-league style scoreboard for every player, the "
          "round-by-round breakdown, and CSV, JSON and image exports. It's also where you **confirm** a match "
          "so it counts in your stats.",
          "dashboard", ("How do I add my matches?", "What is EPS?")),
    Topic("ask", "The Ask page",
          ("ask page", "ask tab", "questions", "what can i ask", "example questions", "plain english"),
          "**Ask** answers plain-English questions about every match in your stats: trends (“my K/D over my "
          "last 10 matches”), rankings (“top 5 players by EPS”), comparisons (“attack vs defense”), records, "
          "counts and match lists, with a table and a chart. If it can't answer something the way you asked, "
          "press **Report** so the developers can add it.",
          "ask", ("What's my best map?", "Top 5 players by EPS")),
    Topic("charts", "Charts",
          ("charts", "chart", "graph", "graphs", "plot", "visualize", "visualise", "visual", "pie chart",
           "heatmap", "scatter", "histogram", "advanced charts", "advanced options", "trend line",
           "custom stat", "my own stat"),
          "**Charts** draws any stat any way. Type what you want to see, like “my K/D over time vs Sacri”, "
          "“pie of the operators I play”, “heatmap of win rate by map and side” or “scatter K/D vs KOST for every "
          "player”, or pick the chart, stat, grouping, players and filters from the menus. Lines, areas, bars, "
          "stacked bars, pies, scatters, heatmaps, histograms and box plots, with the numbers to export. Turn on "
          "**Advanced** for every stat (post-plant, retakes, man down and more), per match or per round, a stat of "
          "your own (kills minus deaths), any round (the score, the opening duel, the plant, round numbers), "
          "periods side by side, and lines across, trend lines, values and colors. You can also just ask me for a "
          "chart.",
          "charts", ("My K/D over time", "Pie of the operators I play")),
    Topic("players", "Players",
          ("players page", "players tab", "player profile", "profile", "head to head", "head-to-head",
           "side by side", "compare two players", "recent form", "my form", "set a goal", "goal", "goals",
           "player card", "profile card", "export my profile", "share my profile", "changed their name",
           "changes their name", "change their name", "changed my name", "name change", "new name", "old name",
           "renamed", "second account", "smurf", "same player", "other names", "link players", "unlink"),
          "**Players** (in the **Stats** menu) shows one player's profile: their headline numbers, recent form "
          "(and whether it's trending up or down), best maps, top operators and attack vs defense. Pick a second "
          "player under **Compare with** to put them side by side: who's ahead on each stat, and their record as "
          "teammates and against each other. **Goals** on a profile: pick a stat and a target, and see how the "
          "last 10 matches measure up. **Player card** downloads the profile as a picture for a team chat, and "
          "**Export stats** gives its tables as an Excel workbook or a copy for a sheet or Discord. A player who "
          "changes their name stays one player, shown by their newest name: their replays say it's the same "
          "Ubisoft account. **Other names** on a profile links a name the replays can't tell is theirs (a second "
          "account, say), and unlinks it.",
          "players", ("Compare me and my teammate", "My goals")),
    Topic("history", "Match History",
          ("match history", "history", "past matches", "old matches", "notes", "note",
           "video link", "delete a match", "remove a match", "edit a match", "session recap", "recap",
           "match note", "match notes", "update a match", "edit a note", "change a note",
           "last night", "tonight's matches"),
          "**Match History** lists every match in your stats, newest first, with your result. Tick one "
          "to write a note, link its video, open it on the Dashboard or remove it. Tick any number to say what they "
          "were with **Set match type**. Below the "
          "list, **Session recap** sums up one sitting (matches less than 4 hours apart): the record, each match "
          "and every player's numbers.",
          "history", ("My record in scrims",)),
    Topic("types", "match types",
          ("match type", "match types", "tag a match", "tags", "scrim tag", "game day", "game days", "practice matches",
           "stage", "stages", "playoffs", "league or tournament", "tournament", "set match type", "filter matches",
           "match category", "mark a match", "mark my match", "mark matches", "as a scrim", "as scrims",
           "label a match"),
          "Every match can be a type (Game day, Scrim, Practice, Ranked, Casual or your own), a stage of the season "
          "(Regular season, Swiss stage, Play-ins, Playoffs: Finals...) and part of a **league or tournament**. Tick "
          "matches on **Match History** and pick **Set match type**, or set it when you add a match on the Dashboard. "
          "Then one click shows just those on Match History, Players, Operator Analytics, Team Analytics and the "
          "Replays pages, and Ask and Charts understand them: "
          "“our record in playoffs”.",
          "history", ("My record in scrims", "Win rate by stage")),
    Topic("teams", "Team Analytics",
          ("team analytics", "build a team", "make a team", "create a team", "roster", "season teams",
           "lineup", "line up", "a lineup", "our lineup", "the lineup", "my lineup", "a roster", "our roster",
           "the roster", "my roster", "starting five",
           "map pool", "veto", "team stats"),
          "**Team Analytics** has three parts:\n"
          "- **Build a team**: type your players' names and see how the team does together, with each "
          "player's stats. Saved teams are known to Ask by name.\n"
          "- **Season teams**: the season tracker's teams.\n"
          "- **Map pool**: each map's record, attack and defense win rates, opening duels won and best and worst "
          "sites, with a veto hint.",
          "teams", ("Analyze my team", "What's my best map?")),
    Topic("operators", "Operator Analytics",
          ("operator analytics", "operators page", "operator stats", "site performance"),
          "**Operator Analytics** shows how each operator does over all of a player's matches, or in the match "
          "open on the Dashboard, plus how each bomb site goes.",
          "operators", ("Which operators do I play most?", "My best operators")),
    Topic("matchday", "Match day",
          ("match day", "matchday", "upcoming match", "upcoming matches", "schedule", "availability", "plan a match",
           "fixture", "next match", "next opponent", "scout", "scouting", "scouting report", "map veto",
           "veto plan", "plan the veto", "pick and ban", "picks and bans", "calendar", "google calendar",
           "outlook", "ics", "add to calendar", "our matches in my calendar", "time zone", "time zones",
           "post the plan", "who's playing", "who is available", "tell the team"),
          "**Match day** is for planning: add upcoming matches, track who's available and keep preparation "
          "notes; **Add to calendar** saves the matches for Google Calendar, Outlook or Apple Calendar, and **Post "
          "the plan** gives the team chat the next match, the map veto, who's in and your notes. **Scout an "
          "opponent** there shows every meeting with a team you've played, the maps, who on your "
          "side does best against them and their players your stats have, and a **Map veto**: the map to pick and "
          "the one to ban, from your team's map pool. **Share this report** sends it to the "
          "team as a workbook, a picture of the map veto or one Discord message. The panel on the right of every page shows what's next, "
          "with your record against each opponent.",
          "matchday"),
    Topic("board", "Team board",
          ("team board", "team boards", "board", "boards", "custom page", "custom dashboard", "my own page", "panels",
           "pin a chart", "pin an answer", "pin to a board", "arrange panels", "make a team board", "make a board",
           "new board", "create a board", "a team board"),
          "**Team board** (in the **Team** menu) is a page you put together yourself: any question or chart, a "
          "player, the map pool, a scouting report, upcoming matches, who's available and notes, in any order. "
          "Make a board per job, like match prep and review. Everything on it stays up to date with your newest "
          "matches. **Pin to a board** on Ask and Charts adds what you're looking at. A signed-in team shares its "
          "boards; otherwise download one to send to a teammate.",
          "board", ("Analyze my team",)),
    Topic("team_hub", "Team hub",
          ("team hub", "team login", "sign in", "log in", "login", "team account", "members", "roles",
           "recover login"),
          "**Team hub** gives your team one shared login so everyone sees the same stats and plans, with "
          "member profiles and roles. Nothing goes to an outside account provider.",
          "team"),
    Topic("league", "League & Team",
          ("league", "tournament", "necc", "liquipedia", "my team", "pick my team", "division", "find a team",
           "school directory"),
          "**League & Team** is where you say which league or tournament you play in and which team is yours. "
          "A NECC team comes with its roster, colors and logo, so the app sets itself up with nothing typed.",
          "league"),
    Topic("export", "Export & share",
          ("export", "excel", "google sheets", "google sheet", "spreadsheet", "spreadsheets", "sheets", "csv", "xlsx",
           "share my stats", "share stats", "send my stats", "copy to discord", "paste into discord", "workbook",
           "excel workbook", "the season as excel", "download the season", "download my stats", "export my stats",
           "share with my team", "share with the team", "send to my team", "send to the team", "my coach",
           "the coach", "with my team", "with the team", "to my team", "to the team", "discord"),
          "**Export & share** puts your season, or the matches you pick (type, league, stage, map, dates), in one "
          "**Excel workbook** with a sheet for each table: matches, player totals, every player's line in each match, "
          "maps, operators and, if you want it, every round. It opens in Excel and Google Sheets (*File > Import*). "
          "CSV files and JSON too. Every table in the app also has an **Export** menu with the same files and a copy "
          "to paste into Google Sheets, Excel or Discord.",
          "export"),
    Topic("display", "Display & accessibility",
          ("text size", "font size", "bigger text", "larger text", "smaller text", "too small", "hard to read",
           "contrast", "high contrast", "colorblind", "color blind", "colourblind", "colour blind", "accessibility",
           "animations", "reduce motion", "line spacing", "dyslexia", "move the menu", "hide a page", "hide pages",
           "start page", "centered page", "page width"),
          "**Display & accessibility** (in the App menu) changes how the app looks for you: text size, high "
          "contrast, blue and orange for a win and a loss (for red-green colour blindness), plain headings, roomy "
          "line spacing and animations off; and where things are: the menu along the top or in the sidebar, the "
          "page width, the assistant's corner, the page the app opens on and the pages you'd rather not see in the "
          "menu. Or ask me: “make the text bigger”, “turn on high contrast”, “use colorblind colors”.",
          "display"),
    Topic("theme", "Team Theme",
          ("theme", "colors", "colours", "logo", "appearance", "school colors", "branding", "launch chime",
           "dark mode"),
          "**Team Theme** changes the app's colors, names and logo, starting from your team or a NECC school. "
          "In the Windows app it also has desktop options like the launch chime.",
          "theme"),
    Topic("download", "The Windows app",
          ("windows app", "download", "install", "installer", "update", "updates", "new version",
           "browser edition", "portable", "uninstall", "is it safe", "virus", "signed", "on mac", "on a mac", "on my mac", "for mac", "macos", "macbook",
           "linux", "chromebook", "phone", "my phone", "mobile", "iphone", "ipad", "android", "not on windows"),
          "**Get the Windows app** has the installer, a portable zip and a browser edition, plus checksums to "
          "check the download. The Windows app checks GitHub for a newer version and offers it. Not on Windows? "
          "The **browser edition** is the app as one web page that opens in any browser and reads a match's "
          "replay files right there, never uploading them: the scoreboards and round-by-round breakdown, your "
          "saved matches' stats, players' profiles, charts, teams, operators and seasons, Ask, round replays, League & "
          "Team, and Match day with the scouting report, map veto, calendar file and team plan. Teammates on a "
          "Mac or a phone use it.",
          "download"),
    Topic("replay", "Round replay",
          ("round replay", "replay viewer", "replays page", "watch a round", "watch the round", "watch rounds",
           "rewatch", "play back", "playback", "2d replay", "minimap", "kill feed", "trails", "see the round"),
          "**Round replay** (in the **Replays** menu) plays a match's rounds back on the map from above: every "
          "player a dot leaving a trail, with the kill feed, each floor's callouts, and heat maps of that match. "
          "Pick the match, then the round, and play, pause or drag through it.",
          "replay", ("Heat maps of a map",)),
    Topic("heatmaps", "Heat maps",
          ("heat maps page", "heat maps", "heat map", "positions", "player positions", "where players stand",
           "where they play", "where do they play", "where we play", "setups", "callout", "callouts", "rotations"),
          "**Heat maps** (in the **Replays** menu) shows where players spent their time over several matches, by "
          "map, side, phase of the round, round and player, with the time at each callout. Pick the matches against "
          "one opponent to scout their setups, or your own to check yours.",
          "heatmaps", ("Scout Metro Tech",)),
    Topic("dock", "Docking the window",
          ("dock", "docked", "side of the screen", "next to the game", "overlay", "second monitor"),
          "In the Windows app, open the sidebar and press **Dock left** or **Dock right**: the app shrinks to a "
          "narrow panel at the edge of your screen, next to the game or your other apps.",
          None),
    Topic("demo", "The demo season",
          ("demo", "demo season", "sample data", "made up matches", "try it", "example data", "fake matches"),
          "The **demo season** fills every page with twelve made-up league matches so you can try everything "
          "without replays. Your own stats aren't touched. Turn it on or off from the sidebar.",
          None, ("How do I add my matches?",)),
    Topic("assistant", "The assistant",
          ("assistant", "chatbot", "chat bot", "turn off", "turn on", "hide the assistant", "disable",
           "what can you do", "help", "help me", "who are you", "what are you", "how do you work", "commands"),
          "I'm the R6 Match Stats assistant. I can:\n"
          "- **Answer questions about your matches**, anything the Ask page answers: “my K/D on Bank”, "
          "“compare me and Paltry”, “who's our best entry?”\n"
          "- **Analyze** a player or a team: “analyze my stats”, “analyze Paltry”, “analyze my team”, "
          "“what should I work on?”\n"
          "- **Recap and scout**: “how did we do last night?”, “scout Metro Tech”, “who beat us?”, "
          "“my best round”, “my goals”\n"
          "- **Guide you around the app**: “how do I add my matches?”, “where are my replays?”, “show me the "
          "tour”, “what's new?”\n"
          "- **Explain stats**: “what is KOST?”\n"
          "- **Do simple tasks**: “open my last match”, “take me to Team Analytics”, “mark my last match as a "
          "scrim”, “my last 3 matches were playoffs”, “add a note to my last match: work on retakes”, “set my K/D "
          "goal to 1.2”, “start the demo season”, “check for updates”. When a task changes your stats, I ask "
          "first.\n\n"
          "I remember the conversation, so you can follow up with “what about on defense?” or “and Paltry?”. "
          "Turn me off from the sidebar. Everything stays on this computer.",
          None, ("Analyze my stats", "What should I work on?", "How do I add my matches?")),
    Topic("report", "Reporting a question",
          ("report", "report a question", "report a bug", "bug", "feedback", "wrong answer", "suggest",
           "feature request", "developers", "contact"),
          "When I or the Ask page can't answer a question, or answer it the wrong way, press **Report**. "
          "The Windows app keeps the question on this computer, and you can send it to the developers as a GitHub "
          "issue (you see and can edit it first). Your stats aren't included.",
          "ask"),
    Topic("privacy", "Your data",
          ("privacy", "my data", "data", "online", "offline", "internet", "ubisoft account", "ban", "banned",
           "cheat", "cheating", "anti cheat", "battleye", "safe to use", "uploaded", "upload my data", "stored",
           "who can see", "private", "shared", "offline mode", "telemetry", "analytics", "tracking", "tracked",
           "privacy and offline", "back up", "backup", "back up my stats", "where are my stats",
           "stats saved", "stats stored", "where is my data", "where are my matches", "delete my data",
           "delete all my data", "forget my data", "see my stats", "see my data", "see my matches", "read my stats",
           "access my stats", "access my data", "can the developers", "can developers", "can the devs"),
          "R6 Match Stats only reads the replay files Siege has already saved. It never connects to the game, "
          "Ubisoft's servers or your account, never touches the game while it runs, and gives no advantage in a "
          "match. The Windows app keeps your stats on your PC, for nobody else, the developers included: there's "
          "no account, no server and no analytics. What it fetches is public, like a newer version or the team "
          "rosters, and **offline mode** stops even that. **Privacy & offline** shows it all, and the one folder "
          "your stats are in: copy it to back them up, delete it to forget them. It's an unofficial "
          "fan project, not made or endorsed by Ubisoft.",
          "privacy"),
    Topic("sync", "Your stats on more than one PC",
          ("sync", "synced", "syncing", "another pc", "another computer", "other pc", "other computer", "second pc",
           "new pc", "new computer", "laptop", "more than one pc", "more than one computer", "multiple pcs",
           "multiple computers", "multiple devices", "devices", "move my stats", "transfer my stats",
           "library file", "onedrive", "google drive", "dropbox", "icloud", "sync and devices"),
          "**Sync & devices** keeps one collection of matches on every PC you use the app on. Pick a folder they "
          "can all reach (in OneDrive, Google Drive, Dropbox or iCloud, with any email or account you have, a "
          "network folder or a USB stick) and each PC merges the others' matches, notes, match types, teams and "
          "goals into its own: nothing is counted twice, and nothing you removed comes back. Every file it writes is encrypted with "
          "a sync passphrase only you know, so your cloud drive can't read it, and neither can we. There's no "
          "account to make with us, and nothing goes to us. No folder? Save your library as a file, locked with a "
          "passphrase, and merge it on the other PC.",
          "devices", ("Is my data private?",)),
    Topic("about", "About R6 Match Stats",
          ("who made this", "who made the app", "who makes this", "who built this", "who built the app",
           "who created this", "who created the app", "who wrote this", "who developed this", "who developed the app",
           "made this app", "developer", "developers of",
           "open source", "source code", "github", "whats new", "what s new", "what is new", "changelog",
           "release notes",
           "new version", "update", "updates", "version"),
          "R6 Match Stats is an unofficial, free fan project, open source on GitHub. It isn't made or endorsed "
          "by Ubisoft. The Windows app tells you when there's a new version; each release's notes on GitHub say "
          "what's new. Questions or ideas? Press **Report** on an answer, or open an issue on GitHub.",
          "download", ("How do I add my matches?", "Is my data private?")),
]

# ------------------------------------------------------------- the stats --

GLOSSARY: list[Topic] = [
    Topic("eps", "EPS", ("eps", "rating", "performance score"),
          "**EPS** is a whole-match performance score: **100 is the average player in that match**, higher is "
          "better. It weighs kills, deaths, entries, KOST, survival, multikills, clutches, objectives and "
          "trades against everyone else in the match, so a player who wins rounds without many kills can still "
          "rate well. Ubisoft hasn't published its formula, so this one is the app's own."),
    Topic("kd", "K/D", ("kd", "kd ratio", "kdr", "kill death ratio", "kill death"),
          "**K/D** is kills divided by deaths. **1.00** means you trade evenly; above 1 you win more fights "
          "than you lose. It doesn't count objectives or trades, so read it next to KOST and EPS."),
    Topic("kost", "KOST", ("kost",),
          "**KOST** is the share of rounds where you got a **K**ill, the **O**bjective (plant or defuse), "
          "**S**urvived, or were **T**raded. It measures how often you're useful in a round: around **60–65%** "
          "is solid, 70%+ is excellent."),
    Topic("kpr", "KPR", ("kpr", "kills per round"),
          "**KPR** is kills per round. Around **0.7–0.8** is solid; 1.0+ is a fragger's number."),
    Topic("survival", "Survival", ("survival", "srv", "survival rate"),
          "**Survival** is the share of rounds you were still alive at the end. High survival with low kills can "
          "mean you're playing too passively; low survival can mean taking fights without support."),
    Topic("entry", "Entry", ("entry", "entries", "entry kill", "entry death", "opening kill", "opening duel",
                             "first blood", "entry differential", "opening duel win rate", "first kill rate"),
          "An **entry** is the round's first kill (entry kill) or first death (entry death). **Entry +/-** is "
          "entry kills minus entry deaths, and **opening duel %** the share of those first fights you won. Winning the opening duel wins the round far more often, so a "
          "negative entry number costs your team rounds."),
    Topic("clutch", "Clutch", ("clutch", "clutches", "1vx", "1v2", "1v3"),
          "A **clutch** is a round you win as your team's last player alive against one or more opponents "
          "(1vX). Every one you play counts, won or lost, so Ask gives your **clutch win rate** (\"my clutch win "
          "rate\", \"how often do I win 1v1s\") and the clutches you lost."),
    Topic("trade", "Trades", ("trade", "trades", "trade kill", "traded", "refrag"),
          "A **trade kill** is killing the opponent who just killed your teammate, within a few seconds. "
          "**Deaths traded** counts your deaths a teammate avenged: a high number means you're dying in places "
          "your team can cover."),
    Topic("situations", "Round situations", ("retake", "retakes", "post plant", "post-plant", "postplant",
                                             "man down", "plant rate", "round situations", "bounce back",
                                             "momentum", "overtime", "4v5", "5v4"),
          "The situations that decide rounds, counted once per round for your side:\n"
          "- **Plant rate**: attack rounds where the defuser got planted.\n"
          "- **Post-plant**: attack rounds won after planting.\n"
          "- **Retake**: defense rounds won after the other team planted.\n"
          "- **Man down**: rounds your side went 2+ players down, how often it got back to even, and won anyway.\n"
          "- **Opening duel**: rounds your side won the first fight (the other team lost the first player), and "
          "how often it won the round after winning it (up 5v4) and after losing it (down 4v5).\n"
          "- **After a lost round**: how often your side won the very next round (bouncing back), and after a won "
          "one.\n"
          "- **Overtime**: the maps that went past their regulation rounds (6 in Ranked), and their overtime "
          "rounds.\n\n"
          "Ask “how often do we win after planting?”, “our retakes”, “do we win after the opening kill?”, “how "
          "often do we win a 4v5?”, “our overtime record” or “do we bounce back after losing a round?”, or see "
          "them on Team Analytics."),
    Topic("hs", "Headshot %", ("headshot", "headshots", "hs", "headshot rate", "headshot percentage"),
          "**Headshot %** is the share of your kills that were headshots. 40–50% is typical; higher usually means "
          "good crosshair placement."),
    Topic("multikill", "Multikills", ("multikill", "multikills", "ace", "aces", "3k", "4k", "5k"),
          "A **multikill round** is a round with two or more kills; a **3K** or **4K** round has exactly three or "
          "four, and an **ace** is all five."),
    Topic("win_rate", "Win rate", ("win rate", "winrate", "win percentage", "round win rate"),
          "**Win %** is the share of matches won. Split by map, side, site or operator it counts **rounds** "
          "won instead, since a match has many of those."),
]

# ------------------------------------------------------------ coaching tips --

# what to work on when a stat is weak, keyed by the metric
TIPS: dict[str, str] = {
    "kd": "Take fewer 50/50 fights: hold angles your teammates can trade from, and reposition after a kill "
          "instead of re-peeking the same spot.",
    "kost": "Find a way to matter every round: play for the trade, carry the defuser, or stay alive with "
            "utility left. A round with nothing in it is a round your team plays 4v5.",
    "survival": "You're dying a lot. Pre-place your crosshair, use drones and cams before you swing, and fall "
                "back when a fight goes wrong instead of finishing it alone.",
    "entry": "You're losing opening duels. Entry with a teammate behind you so your death can be traded, use a "
             "flash or drone first, or leave first contact to your entry fragger.",
    "hs": "Work on crosshair placement: keep it at head height on the angles you clear, and practice "
          "tap-firing at range.",
    "kpr": "Look for more impact: play closer to the action, and take the fights your team sets up for you.",
    "clutches": "In 1vX, slow down: play the clock, the defuser and sound rather than hunting.",
    "win_rate": "Look at where the rounds go: your map pool and attack vs defense split show which maps and "
                "sides to practice or ban.",
}


# ---------------------------------------------------------------- matching --

def _norm(text: str) -> str:
    text = re.sub(r"\bk\s*[/\-]\s*d\b", "kd", fold(text))
    return " " + re.sub(r"[^0-9a-z]+", " ", text).strip() + " "


def _score(topic: Topic, text: str) -> int:
    """How well a topic matches a question: the length of its longest phrase in it (0 if none)."""
    return max((len(w) for w in topic.words if f" {_norm(w).strip()} " in text), default=0)


_DEFINE = re.compile(r"\b(what (is|are|s|does|do)|whats|define|definition|meaning|mean|means|explain|"
                     r"stand for|stands for|how is .* (worked out|calculated|counted)|how do you (count|calculate)|"
                     r"how (does|do) (an? |the )?\w+( \w+)? work)\b")
_HOW_TO = re.compile(r"\b(how (do|can|to|should)|where (do|can|is|are)|can i|help|guide|walk me|show me how|"
                     r"tutorial|what does .* page|what is the .* (page|tab|hub)|whats the .* (page|tab|hub)|"
                     r"how (does|do) .{1,40} work|"
                     r"turn (on|off)|is it|does it|will i|whats new|what s new|who (made|makes|built|created|wrote|developed) (this|the|r6)\b(?! best| most| top)|"
                     r"(uploaded|uploads|sent|shared|stored) (anywhere|online|to|somewhere)|"
                     r"^(please )?(delete|erase|wipe) (all )?(of )?(my|our) (data|stats)|"
                     r"(is|are) (my|our) (data|stats|replays|matches|info|information|files)|"
                     r"can (anyone|anybody|someone|somebody|the developers|developers|the devs|devs|you|ubisoft) "
                     r"(see|read|access|get))\b")
# a question that opens by asking to take the stats somewhere is about the app, even when it names a stat
# ("export my operators", "share my K/D with the team"); "my share of the kills" isn't one
_TAKE_AWAY = re.compile(r"^(please )?(export|share|send|sync|download|back up|backup|transfer|print) "
                        r"(my|our|the|a|an|this|these|that|it|them|all|every|stats|everything|players|operators|"
                        r"maps|matches|rounds|history|scoreboards?|tables?|reports?|season)\b")


def takes_it_away(question: str) -> bool:
    """Whether a question asks to take the stats out of the app: export, share, send or sync them."""
    return bool(_TAKE_AWAY.search(_norm(question).strip()))


def define(question: str) -> Topic | None:
    """The stat a "what is KOST?" question asks about, if it's one of those."""
    text = _norm(question)
    if not _DEFINE.search(text.strip()):
        return None
    best = max(GLOSSARY, key=lambda t: _score(t, text))
    return best if _score(best, text) else None


def guide(question: str, any_wording: bool = False) -> Topic | None:
    """The part of the app a "how do I...?" question asks about. With any_wording, a question that just
    names a part of the app ("match history") counts too."""
    text = _norm(question)
    if not (any_wording or _HOW_TO.search(text.strip()) or _TAKE_AWAY.search(text.strip())):
        return None
    best = max(GUIDE, key=lambda t: _score(t, text))
    return best if _score(best, text) >= 4 else None


def page_topic(page: str) -> Topic | None:
    """The guide to one tab (a key of tab.PAGES)."""
    return next((t for t in GUIDE if t.page == page), None)


def topic(key: str) -> Topic:
    return next(t for t in GUIDE + GLOSSARY if t.key == key)
