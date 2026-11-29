"""Season profiles for MLS and NWSL players from the American Soccer Analysis API.

American Soccer Analysis (ASA) publishes season totals with its own xG, expected
passing and goals added (g+) models, under CC BY-SA 4.0. It has no pitch locations,
so its scouting pages show a value-by-action breakdown instead of pitch maps.

Only regular-season matches are used, so every team's players are compared over the
same schedule. Penalties are removed by asking for penalty shots separately and
subtracting them, since filtering them out directly would drop players with none.
"""
from __future__ import annotations

import datetime
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from . import data, scouting

API = "https://app.americansocceranalysis.com/api/v1"
SOURCE = {"name": "American Soccer Analysis", "url": "https://www.americansocceranalysis.com", "license": "CC BY-SA 4.0",
          "license_url": "https://creativecommons.org/licenses/by-sa/4.0/"}
LEAGUES = {"mls": ("MLS", 2013), "nwsl": ("NWSL", 2016)}
REGULAR = {"stage_name": "Regular Season"}

POSITION_GROUP = {"GK": "GK", "CB": "CB", "FB": "FB", "DM": "CM", "CM": "CM", "AM": "AM", "W": "AM", "ST": "ST"}
POSITION_LABEL = {"GK": "Goalkeeper", "CB": "Centre-back", "FB": "Full-back", "DM": "Defensive midfielder",
                  "CM": "Central midfielder", "AM": "Attacking midfielder", "W": "Winger", "ST": "Striker"}
ACTIONS = [("Shooting", "Shooting"), ("Passing", "Passing"), ("Receiving", "Receiving"),
           ("Dribbling", "Dribbling"), ("Interrupting", "Defending"), ("Fouling", "Fouling")]

GPLUS = " Goals added (g+) is ASA's model of how much each action changed the team's chance of scoring and conceding."
METRICS = [
    ("np_goals", "Non-penalty goals", "Shooting", "np_goals", None, False, 0, "Goals not from penalties, per 90."),
    ("np_xg", "Non-penalty xG", "Shooting", "np_xg", None, False, 0, "ASA expected goals from all non-penalty shots, per 90."),
    ("np_shots", "Shots", "Shooting", "np_shots", None, False, 0, "Non-penalty shots, per 90."),
    ("xg_per_shot", "xG per shot", "Shooting", "np_xg", "np_shots", False, 10, "Average quality of a non-penalty shot. Needs 10+ shots."),
    ("finishing", "Goals minus xG", "Shooting", "finishing", None, False, 0,
     "Non-penalty goals minus non-penalty xG, per 90. Finishing swings a lot from season to season, so treat one year with care."),
    ("xa", "Expected assists (xA)", "Creating", "xa", None, False, 0, "xG of the shots a player's passes set up, per 90."),
    ("key_passes", "Key passes", "Creating", "key_passes", None, False, 0, "Passes leading directly to a shot, per 90."),
    ("assists", "Assists", "Creating", "assists", None, False, 0, "Passes leading directly to a goal, per 90."),
    ("passes", "Passes attempted", "Passing", "passes", None, False, 0, "All attempted passes, per 90."),
    ("pass_pct", "Pass completion", "Passing", "pass_pct", "raw:passes", False, 100, "Share of attempted passes completed. Needs 100+ passes."),
    ("pass_over_expected", "Completion above expected", "Passing", "pass_over_expected", "raw:passes", False, 100,
     "Extra passes completed per 100 attempts compared with ASA's model of how hard each pass was. Rewards accuracy on difficult passes."),
    ("touch_pct", "Share of team touches", "Passing", "touch_pct", "raw:passes", False, 100,
     "Share of the team's touches that were this player's: a measure of involvement."),
    ("gplus_total", "Total goals added", "Goals added", "gplus_total", None, False, 0, "The value of everything a player did on the ball, in goals, per 90." + GPLUS),
    ("gplus_shooting", "Shooting value", "Goals added", "gplus_shooting", None, False, 0, "Goals added by shooting, per 90." + GPLUS),
    ("gplus_passing", "Passing value", "Goals added", "gplus_passing", None, False, 0, "Goals added by passing, per 90." + GPLUS),
    ("gplus_receiving", "Receiving value", "Goals added", "gplus_receiving", None, False, 0,
     "Goals added by getting on the ball in useful places, per 90." + GPLUS),
    ("gplus_dribbling", "Dribbling value", "Goals added", "gplus_dribbling", None, False, 0, "Goals added by carrying and taking players on, per 90." + GPLUS),
    ("gplus_interrupting", "Defending value", "Goals added", "gplus_interrupting", None, False, 0,
     "Goals added by tackles, interceptions, blocks and clearances (ASA calls this interrupting), per 90." + GPLUS),
    ("gplus_fouling", "Fouling value", "Goals added", "gplus_fouling", None, False, 0,
     "Goals added or lost through fouls committed and won, per 90. Usually negative; higher is better." + GPLUS),
]
CATEGORY_ORDER = {
    "CB": ["Goals added", "Passing", "Creating", "Shooting"],
    "FB": ["Goals added", "Passing", "Creating", "Shooting"],
    "CM": ["Passing", "Goals added", "Creating", "Shooting"],
    "AM": ["Creating", "Goals added", "Shooting", "Passing"],
    "ST": ["Shooting", "Goals added", "Creating", "Passing"],
}
PIZZA = ["np_goals", "np_xg", "np_shots", "xg_per_shot", "xa", "key_passes", "passes", "pass_pct",
         "pass_over_expected", "gplus_receiving", "gplus_dribbling", "gplus_passing", "gplus_interrupting", "gplus_total"]
TOTAL_KEYS = ("np_goals", "np_xg", "pens", "pen_goals", "assists", "xa", "np_shots", "key_passes", "gplus_total", "gplus_above_total")


# ------------------------------------------------------------------ http

def _current_season(season: str) -> bool:
    return int(season[:4]) >= datetime.date.today().year


def _get(path: str, params: dict | None = None, max_age: float = 7 * 86400):
    params = params or {}
    key = path.strip("/").replace("/", "_") + "".join(f"_{k}-{v}" for k, v in sorted(params.items()))
    target = data.CACHE / "asa" / (re.sub(r"[^A-Za-z0-9_.-]+", "-", key) + ".json")
    if target.exists() and time.time() - target.stat().st_mtime < max_age:
        return json.loads(target.read_text())
    for attempt in range(3):
        try:
            resp = requests.get(API + path, params=params, timeout=60)
            resp.raise_for_status()
            payload = resp.json()
            break
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))
    if isinstance(payload, dict) and "error" in payload:
        raise LookupError(f"American Soccer Analysis returned an error for {path}: {payload['error']}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload))
    return payload


def _season_age(season: str) -> float:
    # A season under way changes weekly; a finished one only when ASA revises a model.
    return 86400 if _current_season(season) else 30 * 86400


def _people(league: str) -> dict:
    return {p["player_id"]: p for p in _get(f"/{league}/players")}


def _teams(league: str) -> dict:
    return {t["team_id"]: t["team_name"] for t in _get(f"/{league}/teams", max_age=30 * 86400)}


def _base(league: str, season: str) -> list[dict]:
    return _get(f"/{league}/players/xgoals", {"season_name": season, **REGULAR}, _season_age(season))


# ------------------------------------------------------------------ seasons

def seasons() -> list[dict]:
    year = datetime.date.today().year
    return [{"source": SOURCE["name"], "competition": name, "seasons": f"{first}–{year}", "league": league}
            for league, (name, first) in LEAGUES.items()]


def load_season(league: str, season: str) -> dict:
    if league not in LEAGUES:
        raise LookupError(f"Unknown league {league!r}; American Soccer Analysis scouting covers {', '.join(LEAGUES)}.")
    if not re.fullmatch(r"\d{4}", season):
        raise LookupError(f"{season!r} is not a season; American Soccer Analysis seasons are years such as 2025.")
    age = _season_age(season)
    base = _base(league, season)
    if not base:
        raise LookupError(f"American Soccer Analysis has no {LEAGUES[league][0]} data for {season}.")
    pens = {r["player_id"]: r for r in _get(f"/{league}/players/xgoals", {"season_name": season, "shot_pattern": "Penalty", **REGULAR}, age)}
    xpass = {r["player_id"]: r for r in _get(f"/{league}/players/xpass", {"season_name": season, **REGULAR}, age)}
    gplus = {r["player_id"]: {d["action_type"]: d for d in r["data"]}
             for r in _get(f"/{league}/players/goals-added", {"season_name": season, **REGULAR}, age)}
    people, teams = _people(league), _teams(league)

    players = []
    for r in base:
        pid, pos = r["player_id"], r["general_position"]
        pen = pens.get(pid, {})
        t = {
            "np_goals": r["goals"] - pen.get("goals", 0), "np_xg": r["xgoals"] - pen.get("xgoals", 0),
            "np_shots": r["shots"] - pen.get("shots", 0), "pens": pen.get("shots", 0), "pen_goals": pen.get("goals", 0),
            "key_passes": r["key_passes"], "assists": r["primary_assists"], "xa": r["xassists"],
        }
        t["finishing"] = t["np_goals"] - t["np_xg"]
        x = xpass.get(pid)
        if x:
            t.update(passes=x["attempted_passes"], pass_pct=x["pass_completion_percentage"],
                     pass_over_expected=x["passes_completed_over_expected_p100"], touch_pct=x["share_team_touches"])
        g = gplus.get(pid, {})
        for action, _ in ACTIONS:
            t["gplus_" + action.lower()] = g.get(action, {}).get("goals_added_raw", 0.0)
            t["gplus_above_" + action.lower()] = g.get(action, {}).get("goals_added_above_avg", 0.0)
        t["gplus_total"] = sum(t["gplus_" + a.lower()] for a, _ in ACTIONS)
        t["gplus_above_total"] = sum(t["gplus_above_" + a.lower()] for a, _ in ACTIONS)

        team_ids = r["team_id"] if isinstance(r["team_id"], list) else [r["team_id"]]
        names = [teams.get(tid, tid) for tid in team_ids]
        info = people.get(pid, {})
        players.append({
            "id": pid, "name": info.get("player_name", pid), "country": info.get("nationality"),
            "team": " / ".join(names), "teams": names, "position": POSITION_LABEL.get(pos, pos),
            "group": POSITION_GROUP.get(pos, "CM"), "minutes": r["minutes_played"],
            "apps": x.get("count_games") if x else None, "starts": None,
            "totals": {k: round(v, 4) if isinstance(v, float) else v for k, v in t.items()},
        })
    return {"league": league, "competition": LEAGUES[league][0], "season": season,
            "in_progress": _current_season(season), "players": players}


# ------------------------------------------------------------------ players

def search_players(query: str, competition: str = "") -> list[dict]:
    words = data.fold(query).split()
    comp_words = data.fold(competition).split()
    found = []
    for league, (name, first) in LEAGUES.items():
        for p in _people(league).values():
            if not all(w in data.fold(p.get("player_name", "")) for w in words):
                continue
            for season in p.get("season_name") or []:
                if int(season[:4]) >= first and all(w in data.fold(f"{name} {season}") for w in comp_words):
                    found.append((league, season, p))
    # Team and minutes need the season tables; they are shared by every player in a
    # season and cached, so this costs one request per distinct season.
    tables = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        keys = sorted({(lg, s) for lg, s, _ in found})
        for key, rows in zip(keys, pool.map(lambda k: _base(*k), keys)):
            tables[key] = {r["player_id"]: r for r in rows}
    teams = {lg: _teams(lg) for lg in {lg for lg, _ in tables}}
    hits = []
    for league, season, p in found:
        row = tables[(league, season)].get(p["player_id"])
        if not row:
            continue  # on a roster but never played a regular-season minute
        team_ids = row["team_id"] if isinstance(row["team_id"], list) else [row["team_id"]]
        hits.append({
            "report_key": f"asa:{league}:{season}:{p['player_id']}", "name": p["player_name"],
            "teams": [teams[league].get(t, t) for t in team_ids], "minutes": row["minutes_played"],
            "position": POSITION_LABEL.get(row["general_position"]), "nationality": p.get("nationality"),
            "competition": LEAGUES[league][0], "season": season,
            "source": SOURCE["name"], "in_progress": _current_season(season),
        })
    return sorted(hits, key=lambda h: (h["season"], h["minutes"]), reverse=True)


def asa_tiles(player: dict) -> list[list[str]]:
    t, m = player["totals"], player["minutes"]
    apps = f"{player['apps']} apps" if player.get("apps") else "regular season"
    above = t.get("gplus_above_total", 0)
    return [
        ["Minutes", f"{m:,}", apps],
        ["Non-penalty goals", str(t["np_goals"]), f"+{t['pen_goals']} of {t['pens']} penalties" if t["pens"] else "no penalties taken"],
        ["Non-penalty xG", f"{t['np_xg']:.1f}", scouting._per90(t["np_xg"], m)],
        ["Assists", str(t["assists"]), f"{t['key_passes']} key passes"],
        ["Expected assists", f"{t['xa']:.1f}", scouting._per90(t["xa"], m)],
        ["Goals added", f"{t['gplus_total']:+.2f}", f"{above:+.2f} vs an average {player['position'].lower()}"],
    ]


def load_player(league: str, season: str, player_id: str) -> tuple[dict, dict, dict]:
    s = load_season(league, season)
    player = next((p for p in s["players"] if p["id"] == player_id), None)
    if player is None:
        raise LookupError(f"Player {player_id} has no regular-season minutes in {s['competition']} {season}. "
                          "Use find_players to get the right report_key.")
    if player["group"] == "GK":
        raise LookupError(f"{player['name']} is a goalkeeper. Goalkeeper scouting needs its own metrics and is not covered yet.")
    return s, player, profile_for(s, player)


def profile_for(season: dict, player: dict) -> dict:
    label = f"the {season['competition']} {season['season']} regular season" + (" so far" if season["in_progress"] else "")
    prof = scouting.profile(player, season["players"], label, metrics=METRICS, category_order=CATEGORY_ORDER,
                            tiles=asa_tiles, total_keys=TOTAL_KEYS, pizza=PIZZA)
    prof["in_progress"] = season["in_progress"]
    return prof


def page(season: dict, player: dict, prof: dict, home: str | None = None) -> str:
    t = player["totals"]
    breakdown = {
        "title": "Value added by action",
        "subtitle": f"Goals added compared with an average {player['position'].lower()} over the same minutes, season total",
        "rows": [{"label": label, "value": round(t["gplus_above_" + action.lower()], 3)} for action, label in ACTIONS],
        "total": round(t["gplus_above_total"], 3),
    }
    method = (
        f"Numbers cover regular-season matches of {season['competition']} {season['season']}"
        + (", which is still in progress" if season["in_progress"] else "")
        + ", from American Soccer Analysis's public data. Penalties are removed from goals, shots and xG. A player's role "
        "is ASA's most common position for them that season. Percentiles rank each rate against the comparison group. "
        "A dash means too few attempts to rate fairly. Similarity is the cosine of standardised per-90 profiles, so it "
        "reflects style as well as volume. ASA's models differ from StatsBomb's, so don't compare these percentiles "
        "with a report built from StatsBomb data. The data is licensed CC BY-SA 4.0."
    )
    return scouting.render_page(season["competition"], season["season"], prof, SOURCE, method, breakdown=breakdown, home=home)


# ------------------------------------------------------------------ form

def in_form(league: str = "mls", days: int = 35, min_minutes: int = 360, n: int = 12) -> dict | None:
    """Players with the most goals added per 90, above the average for their position,
    over the last `days` days of matches in the current season (playoffs included).

    The window ends at the latest played match, not today, so it still means
    something after the season has finished.
    """
    if league not in LEAGUES:
        raise LookupError(f"Unknown league {league!r}; American Soccer Analysis covers {', '.join(LEAGUES)}.")
    year = str(datetime.date.today().year)
    games = [g for g in _get(f"/{league}/games", {"season_name": year}, 86400) if g.get("status") == "FullTime"]
    if not games:
        return None
    end = max(g["date_time_utc"][:10] for g in games)
    start = (datetime.date.fromisoformat(end) - datetime.timedelta(days=days - 1)).isoformat()
    window = {"start_date": start, "end_date": end}
    gplus = _get(f"/{league}/players/goals-added", window, 86400)
    xg = {r["player_id"]: r for r in _get(f"/{league}/players/xgoals", window, 86400)}
    people, teams = _people(league), _teams(league)
    rows = []
    for r in gplus:
        pos, minutes = r["general_position"], r["minutes_played"]
        if pos == "GK" or minutes < min_minutes:
            continue
        above = sum(d["goals_added_above_avg"] for d in r["data"])
        x = xg.get(r["player_id"], {})
        team_ids = r["team_id"] if isinstance(r["team_id"], list) else [r["team_id"]]
        rows.append({
            "id": r["player_id"], "name": people.get(r["player_id"], {}).get("player_name", r["player_id"]),
            "team": " / ".join(teams.get(t, t) for t in team_ids), "position": POSITION_LABEL.get(pos, pos),
            "minutes": minutes, "gplus_above_per90": round(above * 90 / minutes, 3), "gplus_above": round(above, 2),
            "goals": x.get("goals", 0), "assists": x.get("primary_assists", 0),
            "xg": round(x.get("xgoals", 0), 2), "xa": round(x.get("xassists", 0), 2),
        })
    rows.sort(key=lambda r: -r["gplus_above_per90"])
    return {"competition": LEAGUES[league][0], "season": year, "start": start, "end": end, "days": days,
            "min_minutes": min_minutes, "players": rows[:n]}
