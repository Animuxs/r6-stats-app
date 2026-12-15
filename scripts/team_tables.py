"""Identical detailed player columns for built teams and season teams in every edition."""
from typing import Any

from ask_engine import named_team, player_report
from metrics_engine import pro_league_row, round_eps
from stats_db import EVENT, nice_time


def opponent(r: dict[str, Any]) -> str:
    """The team this one played, when it has a name of its own."""
    other = r["team1"] if r["team"] == 0 else r["team0"]
    return other.strip() if named_team(other) else ""


def score(r: dict[str, Any]) -> str:
    """A team's score in a match, its own first."""
    return f"{r['score0']}–{r['score1']}" if r["team"] == 0 else f"{r['score1']}–{r['score0']}"


def match_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each of a team's matches (StatsDB.team_matches) as both editions list them: when, where, against whom,
    and the score from the team's side."""
    return [{"When": nice_time(r["played_at"]), "Map": r["map"], "Against": opponent(r), "Type": r["type"],
             "Stage": r["stage"], EVENT: r["event"], "Score": score(r), "Result": {1: "Win", 0: "Loss"}.get(r["won"], "Draw"),
             "Players": r["players"]} for r in rows]


def player_table(records: list[dict]) -> list[dict]:
    table = []
    for r in sorted(records, key=lambda r: -(r["eps"] or 0)):
        row = pro_league_row(
            team=0, player=r["name"], eps=round_eps(r["eps"] or 0), kills=r["kills"], deaths=r["deaths"],
            entry_kills=r["entry_kills"], entry_deaths=r["entry_deaths"], kost_pct=r["kost"] or 0,
            kpr=r["kpr"] or 0, hs_pct=r["hs"] or 0, srv_pct=r["survival"] or 0, clutches=r["clutches"],
            multikills=r["multikills"], objectives=r["objectives"], traded=r["traded"], trade_kills=r["trade_kills"])
        row.pop("Team")
        player, eps = row.pop("Player"), row.pop("EPS")
        table.append({"Player": player, "Matches": r["matches"], "EPS": eps,
                      "All-time EPS": "—" if r["all_time_eps"] is None else str(r["all_time_eps"]), **row, "Rounds": r["rounds"],
                      "K / D / A": f"{r['kills']} / {r['deaths']} / {r.get('assists', 0)}",
                      "K/D": round(r["kills"] / r["deaths"], 2) if r["deaths"] else r["kills"],
                      "Entry +/-": r["entry_kills"] - r["entry_deaths"]})
    return table


def season_player_table(db, manager, team: str, match_ids: list[str] | None = None) -> list[dict]:
    """A season team's players over the matches counted for them, or only those of match_ids."""
    stats = manager.get_team_stats(team)
    if not stats:
        return []
    rows = []
    for p in stats.member_stats:
        ids = [r["match_id"] for r in manager.match_history([p.username])
               if match_ids is None or r["match_id"] in match_ids]
        row = player_report(db, p.username, ids)
        if row:
            rows.append(row)
        elif match_ids is None:
            # Preserve historic totals when old replay data predates the main stats database.
            rounds, t = p.totals["rounds_played"], p.totals
            rows.append(dict(name=p.username, matches=len(ids), eps=p.eps, all_time_eps=None,
                             rounds=rounds, assists=t["assists"], kills=t["kills"], deaths=t["deaths"], entry_kills=t["entry_kills"],
                             entry_deaths=t["entry_deaths"], kost=p.kost_pct, kpr=t["kills"] / rounds if rounds else 0,
                             hs=p.hs_pct, survival=100 * t["kost_survive"] / rounds if rounds else 0,
                             clutches=p.clutches_won, multikills="—", objectives=t["plants"] + t["defuses"],
                             traded=t["kost_traded"], trade_kills="—"))
    table = player_table(rows)
    for row in table:
        row["EPS"] = str(row["EPS"])
    return table
