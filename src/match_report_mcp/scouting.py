"""Season-long player profiles from StatsBomb Open Data, for scouting reports.

A scouting profile only means something against a fair comparison group, so this
works on complete league seasons: every match of the season is processed once,
reduced to per-player totals and pitch locations, and cached as one small file.
Raw event files are not kept (a season is over 1 GB uncompressed).
"""
from __future__ import annotations

import json
import math
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable

import requests

from . import data

SCHEMA = 2
MIN_MINUTES = 900  # ten full matches: below this, per-90 rates swing too much to rank
FULL_SEASON_MATCHES = 150
PERIOD_START = {1: 0, 2: 45, 3: 90, 4: 105}

POSITION_GROUP = {
    "Goalkeeper": "GK",
    "Center Back": "CB", "Right Center Back": "CB", "Left Center Back": "CB",
    "Right Back": "FB", "Left Back": "FB", "Right Wing Back": "FB", "Left Wing Back": "FB",
    "Center Defensive Midfield": "CM", "Right Defensive Midfield": "CM", "Left Defensive Midfield": "CM",
    "Center Midfield": "CM", "Right Center Midfield": "CM", "Left Center Midfield": "CM",
    "Right Midfield": "AM", "Left Midfield": "AM", "Right Wing": "AM", "Left Wing": "AM",
    "Center Attacking Midfield": "AM", "Right Attacking Midfield": "AM", "Left Attacking Midfield": "AM",
    "Center Forward": "ST", "Right Center Forward": "ST", "Left Center Forward": "ST", "Secondary Striker": "ST",
}
GROUP_LABEL = {
    "GK": ("goalkeeper", "goalkeepers"),
    "CB": ("centre-back", "centre-backs"),
    "FB": ("full-back or wing-back", "full-backs and wing-backs"),
    "CM": ("central or defensive midfielder", "central and defensive midfielders"),
    "AM": ("winger or attacking midfielder", "wingers and attacking midfielders"),
    "ST": ("striker", "strikers"),
}
# Which categories lead the page for each role: a centre-back is judged on
# defending and distribution first, a striker on shooting.
CATEGORY_ORDER = {
    "CB": ["Defending", "Passing", "Carrying", "Ball security", "Creating", "Shooting"],
    "FB": ["Carrying", "Creating", "Defending", "Passing", "Ball security", "Shooting"],
    "CM": ["Passing", "Defending", "Creating", "Carrying", "Ball security", "Shooting"],
    "AM": ["Creating", "Carrying", "Shooting", "Passing", "Ball security", "Defending"],
    "ST": ["Shooting", "Creating", "Carrying", "Passing", "Ball security", "Defending"],
}

SET_PIECES = {"Corner", "Free Kick", "Throw-in", "Goal Kick", "Kick Off"}
SUCCESS = {"Won", "Success", "Success In Play", "Success Out"}
ON_TARGET = {"Goal", "Saved", "Saved to Post", "Saved To Post"}
ON_BALL = {"Pass", "Ball Receipt*", "Shot", "Dribble", "Clearance", "Interception", "Ball Recovery", "Miscontrol"}
DEFENSIVE = {"Pressure", "Interception", "Ball Recovery", "Block", "Clearance"}
GRID_X, GRID_Y = 12, 8  # 10x10-unit cells on StatsBomb's 120x80 pitch
# Defending counts depend on how much of the ball the opponent had: a midfielder on
# a side with 65% possession has far less to do than one on a side with 35%. These
# are rescaled per match to what they would be at 50% possession.
POSSESSION_ADJUSTED = ("pressures", "counterpressures", "tackles_won", "interceptions", "recoveries")
PADJ = " Adjusted to 50% possession, so players on dominant teams are not marked down for having less defending to do."


# ------------------------------------------------------------------ metrics
# key, label, category, numerator, denominator (None = per 90), lower_is_better,
# minimum denominator for a ratio to count, definition shown on the page.
METRICS = [
    ("np_goals", "Non-penalty goals", "Shooting", "np_goals", None, False, 0, "Goals from open play and free kicks, per 90."),
    ("np_xg", "Non-penalty xG", "Shooting", "np_xg", None, False, 0, "StatsBomb expected goals from all non-penalty shots, per 90."),
    ("np_shots", "Shots", "Shooting", "np_shots", None, False, 0, "Non-penalty shots, per 90."),
    ("xg_per_shot", "xG per shot", "Shooting", "np_xg", "np_shots", False, 10, "Average quality of a non-penalty shot. Needs 10+ shots."),
    ("box_receptions", "Receptions in the box", "Shooting", "box_receptions", None, False, 0, "Passes received inside the opposition penalty area, per 90."),
    ("xa", "Expected assists (xA)", "Creating", "xa", None, False, 0, "xG of the shots a player's passes set up, per 90."),
    ("key_passes", "Key passes", "Creating", "key_passes", None, False, 0, "Passes leading directly to a shot, per 90."),
    ("assists", "Assists", "Creating", "assists", None, False, 0, "Passes leading directly to a goal, per 90."),
    ("box_passes", "Passes into the box", "Creating", "box_passes", None, False, 0, "Completed open-play passes ending in the opposition penalty area, per 90."),
    ("passes_completed", "Passes completed", "Passing", "passes_completed", None, False, 0, "All completed passes, per 90."),
    ("pass_pct", "Pass completion", "Passing", "passes_completed", "passes", False, 100, "Share of attempted passes completed. Needs 100+ passes."),
    ("prog_passes", "Progressive passes", "Passing", "prog_passes", None, False, 0, "Completed open-play passes that move the ball at least 25% and 10 m closer to goal, per 90."),
    ("final_third_passes", "Passes into final third", "Passing", "final_third_passes", None, False, 0, "Completed open-play passes entering the attacking third, per 90."),
    ("prog_carries", "Progressive carries", "Carrying", "prog_carries", None, False, 0, "Carries that move the ball at least 25% and 10 m closer to goal, per 90."),
    ("box_carries", "Carries into the box", "Carrying", "box_carries", None, False, 0, "Carries that enter the opposition penalty area, per 90."),
    ("dribbles_completed", "Dribbles completed", "Carrying", "dribbles_completed", None, False, 0, "Successful take-ons, per 90."),
    ("dribble_pct", "Dribble success", "Carrying", "dribbles_completed", "dribbles", False, 10, "Share of take-ons completed. Needs 10+ attempts."),
    ("pressures", "Pressures", "Defending", "padj_pressures", None, False, 0, "Times closing down an opponent on the ball, per 90." + PADJ),
    ("counterpressures", "Counterpressures", "Defending", "padj_counterpressures", None, False, 0, "Pressures within five seconds of the team losing the ball, per 90." + PADJ),
    ("tackles_won", "Tackles won", "Defending", "padj_tackles_won", None, False, 0, "Tackles that win the ball or put it out of play, per 90." + PADJ),
    ("interceptions", "Interceptions", "Defending", "padj_interceptions", None, False, 0, "Successful interceptions, per 90." + PADJ),
    ("recoveries", "Ball recoveries", "Defending", "padj_recoveries", None, False, 0, "Loose balls won, per 90." + PADJ),
    ("aerials_won", "Aerial duels won", "Defending", "aerials_won", None, False, 0, "Headed duels won, per 90."),
    ("aerial_pct", "Aerial win rate", "Defending", "aerials_won", "aerials", False, 15, "Share of aerial duels won. Needs 15+ duels."),
    ("turnovers", "Ball losses", "Ball security", "turnovers", None, True, 0, "Miscontrols and dispossessions: losing the ball through a bad touch or a tackle, per 90. Lower is better."),
    ("dribbled_past", "Times dribbled past", "Ball security", "dribbled_past", None, True, 0, "Times an opponent got past them, per 90. Lower is better."),
]
METRIC_KEYS = [m[0] for m in METRICS]
# A pizza with every metric is unreadable; these are the ones it shows, one or more per category.
PIZZA = ["np_goals", "np_xg", "np_shots", "xa", "key_passes", "box_passes", "passes_completed", "pass_pct",
         "prog_passes", "prog_carries", "dribbles_completed", "pressures", "tackles_won", "interceptions",
         "recoveries", "aerials_won"]


def _dist_to_goal(p) -> float:
    return math.hypot(120 - p[0], 40 - p[1])


def _progressive(start, end) -> bool:
    before, after = _dist_to_goal(start), _dist_to_goal(end)
    return after <= 0.75 * before and before - after >= 10


def _in_box(p) -> bool:
    return p[0] >= 102 and 18 <= p[1] <= 62


def _cell(p) -> int:
    return min(int(p[1] // 10), GRID_Y - 1) * GRID_X + min(int(p[0] // 10), GRID_X - 1)


# ------------------------------------------------------------------ one match

def _fetch(path: str, attempts: int = 3):
    # A season with one missing match would quietly skew every percentile, so a
    # failed download is retried and then fails the whole build.
    for i in range(attempts):
        try:
            return data._fetch(path)
        except requests.RequestException:
            if i == attempts - 1:
                raise
            time.sleep(1.5 * (i + 1))


def _new_player():
    return {
        "minutes": 0.0, "apps": 0, "starts": 0, "teams": Counter(), "positions": Counter(), "s": Counter(),
        "touch": [0] * (GRID_X * GRID_Y), "defence": [0] * (GRID_X * GRID_Y),
        "shots": [], "prog_passes": [], "prog_carries": [],
    }


def process_match(match_id: int) -> dict:
    events = [e for e in _fetch(f"events/{match_id}.json") if e["period"] <= 4]
    lineups = data.lineups(match_id)
    names = {p["player_id"]: (p.get("player_nickname") or p["player_name"], (p.get("country") or {}).get("name"))
             for side in lineups for p in side["lineup"]}

    lengths = {p: max(e["minute"] + e["second"] / 60 for e in events if e["period"] == p) - PERIOD_START[p]
               for p in sorted({e["period"] for e in events})}
    offsets, total = {}, 0.0
    for p in sorted(lengths):
        offsets[p], total = total, total + lengths[p]

    def t(e):
        return offsets[e["period"]] + e["minute"] + e["second"] / 60 - PERIOD_START[e["period"]]

    players = defaultdict(_new_player)
    on, off, team_of, started = {}, {}, {}, set()
    shot_xg, assist_links = {}, []
    team_passes = Counter()

    for e in events:
        ty = e["type"]["name"]
        if ty == "Starting XI":
            for p in e["tactics"]["lineup"]:
                pid = p["player"]["id"]
                on[pid], team_of[pid] = 0.0, e["team"]["name"]
                started.add(pid)
            continue
        if ty == "Substitution":
            off[e["player"]["id"]] = min(off.get(e["player"]["id"], total), t(e))
            rep = e["substitution"]["replacement"]["id"]
            on[rep], team_of[rep] = t(e), e["team"]["name"]
        card = ((e.get("bad_behaviour") or e.get("foul_committed") or {}).get("card") or {}).get("name")
        if card in ("Red Card", "Second Yellow") and "player" in e:
            off[e["player"]["id"]] = min(off.get(e["player"]["id"], total), t(e))
        if "player" not in e:
            continue

        pid = e["player"]["id"]
        pl = players[pid]
        s = pl["s"]
        if e.get("position"):
            pl["positions"][e["position"]["name"]] += 1
        loc = e.get("location")
        if loc and ty in ON_BALL and not (ty == "Ball Receipt*" and "outcome" in e.get("ball_receipt", {})):
            pl["touch"][_cell(loc)] += 1
        if loc and (ty in DEFENSIVE or (ty == "Duel" and e["duel"]["type"]["name"] == "Tackle")):
            if not (ty == "Ball Recovery" and e.get("ball_recovery", {}).get("recovery_failure")):
                pl["defence"][_cell(loc)] += 1

        if ty == "Shot":
            sh = e["shot"]
            xg, goal = sh["statsbomb_xg"], sh["outcome"]["name"] == "Goal"
            shot_xg[e["id"]] = xg
            if sh["type"]["name"] == "Penalty":
                s["pens"] += 1
                s["pen_goals"] += goal
            else:
                s["np_shots"] += 1
                s["np_xg"] += xg
                s["np_goals"] += goal
                s["np_sot"] += sh["outcome"]["name"] in ON_TARGET
                pl["shots"].append([round(loc[0], 1), round(loc[1], 1), round(xg, 3), int(goal)])
            if sh.get("aerial_won"):
                s["aerials_won"] += 1
        elif ty == "Pass":
            team_passes[e["team"]["name"]] += 1
            p = e["pass"]
            outcome = (p.get("outcome") or {}).get("name")
            if outcome in ("Unknown", "Injury Clearance"):
                continue
            s["passes"] += 1
            done = outcome is None
            s["passes_completed"] += done
            if p.get("goal_assist"):
                s["assists"] += 1
            if p.get("assisted_shot_id"):
                s["key_passes"] += 1
                assist_links.append((pid, p["assisted_shot_id"]))
            if p.get("aerial_won"):
                s["aerials_won"] += 1
            if p.get("cross"):
                s["crosses"] += 1
                s["crosses_completed"] += done
            if done and (p.get("type") or {}).get("name") not in SET_PIECES:
                end = p["end_location"]
                if _progressive(loc, end):
                    s["prog_passes"] += 1
                    pl["prog_passes"].append([round(loc[0], 1), round(loc[1], 1), round(end[0], 1), round(end[1], 1)])
                if loc[0] < 80 <= end[0]:
                    s["final_third_passes"] += 1
                if _in_box(end) and not _in_box(loc):
                    s["box_passes"] += 1
        elif ty == "Ball Receipt*":
            if "outcome" not in e.get("ball_receipt", {}) and _in_box(loc):
                s["box_receptions"] += 1
        elif ty == "Carry":
            end = e["carry"]["end_location"]
            if _progressive(loc, end):
                s["prog_carries"] += 1
                pl["prog_carries"].append([round(loc[0], 1), round(loc[1], 1), round(end[0], 1), round(end[1], 1)])
            if _in_box(end) and not _in_box(loc):
                s["box_carries"] += 1
        elif ty == "Dribble":
            s["dribbles"] += 1
            s["dribbles_completed"] += e["dribble"]["outcome"]["name"] == "Complete"
        elif ty == "Duel":
            kind = e["duel"]["type"]["name"]
            if kind == "Tackle":
                s["tackles"] += 1
                s["tackles_won"] += (e["duel"].get("outcome") or {}).get("name") in SUCCESS
            elif kind == "Aerial Lost":
                s["aerials_lost"] += 1
        elif ty == "Interception":
            s["interceptions"] += e["interception"]["outcome"]["name"] in SUCCESS
        elif ty == "Pressure":
            s["pressures"] += 1
            s["counterpressures"] += bool(e.get("counterpress"))
        elif ty == "Ball Recovery":
            s["recoveries"] += not e.get("ball_recovery", {}).get("recovery_failure")
        elif ty == "Block":
            s["blocks"] += 1
        elif ty == "Clearance":
            s["clearances"] += 1
            s["aerials_won"] += bool(e["clearance"].get("aerial_won"))
        elif ty in ("Miscontrol", "Dispossessed"):
            s["turnovers"] += 1
            if ty == "Miscontrol" and e.get("miscontrol", {}).get("aerial_won"):
                s["aerials_won"] += 1
        elif ty == "Dribbled Past":
            s["dribbled_past"] += 1

    for pid, sid in assist_links:
        players[pid]["s"]["xa"] += shot_xg.get(sid, 0.0)

    all_passes = sum(team_passes.values()) or 1
    for pid, start in on.items():
        pl = players[pid]
        # Share of passes is the usual proxy for possession; clamped so a freak match
        # cannot multiply a player's numbers by more than two.
        opp_share = max(0.25, 1 - team_passes[team_of[pid]] / all_passes)
        for key in POSSESSION_ADJUSTED:
            pl["s"]["padj_" + key] = pl["s"][key] * 0.5 / opp_share
        pl["minutes"] = max(0.0, off.get(pid, total) - start)
        pl["apps"], pl["starts"] = 1, int(pid in started)
        pl["teams"][team_of[pid]] = pl["minutes"]
    for pid, pl in players.items():
        pl["name"], pl["country"] = names.get(pid, (str(pid), None))
    return dict(players)


# ------------------------------------------------------------------ seasons

def full_seasons() -> list[dict]:
    """Competition-seasons with enough matches to compare players across a league."""
    counts = Counter((r["competition"], r["season"]) for r in data.match_index())
    out = []
    for c in data.competitions():
        n = counts.get((c["competition_name"], c["season_name"]), 0)
        if n >= FULL_SEASON_MATCHES:
            out.append({"competition_id": c["competition_id"], "season_id": c["season_id"],
                        "competition": c["competition_name"], "season": c["season_name"],
                        "gender": c.get("competition_gender"), "matches": n,
                        "prepared": _season_path(c["competition_id"], c["season_id"]).exists()})
    return sorted(out, key=lambda r: (r["season"], r["competition"]))


def _season_path(comp_id: int, season_id: int):
    return data.CACHE / "seasons" / f"{comp_id}-{season_id}-v{SCHEMA}.json"


def build_season(comp_id: int, season_id: int, progress: Callable[[int, int], None] | None = None) -> dict:
    """Per-player season totals for one competition-season, built once and cached."""
    path = _season_path(comp_id, season_id)
    if path.exists():
        return json.loads(path.read_text())

    meta = next((c for c in full_seasons() if c["competition_id"] == comp_id and c["season_id"] == season_id), None)
    if not meta:
        raise LookupError("Scouting reports need a complete league season; use list_scouting_seasons to see which exist.")
    matches = data.cached(f"matches/{comp_id}/{season_id}.json")
    season = defaultdict(_new_player)
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(process_match, m["match_id"]) for m in matches]
        for i, fut in enumerate(as_completed(futures), 1):
            for pid, pl in fut.result().items():
                agg = season[pid]
                agg["name"], agg["country"] = pl["name"], pl["country"]
                agg["minutes"] += pl["minutes"]
                agg["apps"] += pl["apps"]
                agg["starts"] += pl["starts"]
                agg["teams"].update(pl["teams"])
                agg["positions"].update(pl["positions"])
                agg["s"].update(pl["s"])
                for grid in ("touch", "defence"):
                    agg[grid] = [a + b for a, b in zip(agg[grid], pl[grid])]
                for key in ("shots", "prog_passes", "prog_carries"):
                    agg[key].extend(pl[key])
            if progress and (i % 10 == 0 or i == len(futures)):
                progress(i, len(futures))

    players = []
    for pid, pl in season.items():
        if pl["minutes"] <= 0 or not pl["positions"]:
            continue
        position = pl["positions"].most_common(1)[0][0]
        s = pl["s"]
        s["aerials"] = s["aerials_won"] + s["aerials_lost"]
        players.append({
            "id": pid, "name": pl["name"], "country": pl["country"],
            "team": pl["teams"].most_common(1)[0][0], "teams": [t for t, _ in pl["teams"].most_common()],
            "position": position, "group": POSITION_GROUP.get(position, "CM"),
            "minutes": round(pl["minutes"]), "apps": pl["apps"], "starts": pl["starts"],
            "totals": {k: round(v, 3) for k, v in s.items()},
            "touch": pl["touch"], "defence": pl["defence"],
            "shots": pl["shots"], "prog_passes": pl["prog_passes"], "prog_carries": pl["prog_carries"],
        })
    result = {"schema": SCHEMA, "competition": meta["competition"], "season": meta["season"],
              "gender": meta["gender"], "matches": len(matches), "players": players}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, separators=(",", ":")))
    tmp.replace(path)
    return result


# ------------------------------------------------------------------ finding players

def search_players(query: str, competition: str = "", progress: Callable[[int, int], None] | None = None) -> list[dict]:
    """Players in full seasons whose name matches every word of `query`.

    Uses lineups (small files) rather than the full season build, so it is quick
    even for seasons that have not been prepared yet.
    """
    words = data.fold(query).split()
    found = {}
    comp_words = data.fold(competition).split()
    seasons = [s for s in full_seasons() if all(w in data.fold(f"{s['competition']} {s['season']}") for w in comp_words)]
    for i, season in enumerate(seasons, 1):
        roster = _season_roster(season)
        if progress:
            progress(i, len(seasons))
        for pid, row in roster.items():
            if all(w in data.fold(row["name"] + " " + row["full_name"]) for w in words):
                found[(pid, season["competition_id"], season["season_id"])] = {
                    "player_id": pid, "name": row["name"], "full_name": row["full_name"],
                    "teams": sorted(row["teams"]), "appearances": row["apps"],
                    "competition": season["competition"], "season": season["season"],
                    "competition_id": season["competition_id"], "season_id": season["season_id"],
                }
    return sorted(found.values(), key=lambda r: -r["appearances"])


def _season_roster(season: dict) -> dict:
    path = data.CACHE / "rosters" / f"{season['competition_id']}-{season['season_id']}.json"
    if path.exists():
        return {int(k): v for k, v in json.loads(path.read_text()).items()}
    matches = data.cached(f"matches/{season['competition_id']}/{season['season_id']}.json")
    roster = {}
    with ThreadPoolExecutor(max_workers=16) as pool:
        for lineup in pool.map(lambda m: data.lineups(m["match_id"]), matches):
            for side in lineup:
                for p in side["lineup"]:
                    row = roster.setdefault(p["player_id"], {"name": p.get("player_nickname") or p["player_name"],
                                                             "full_name": p["player_name"], "teams": [], "apps": 0})
                    if side["team_name"] not in row["teams"]:
                        row["teams"].append(side["team_name"])
                    row["apps"] += bool(p.get("positions"))  # bench players are listed with no positions
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(roster))
    return roster


# ------------------------------------------------------------------ profiles

SOURCE = {"name": "StatsBomb Open Data", "url": "https://github.com/statsbomb/open-data", "license": None}
TOTAL_KEYS = ("np_goals", "np_xg", "pens", "pen_goals", "assists", "xa", "np_shots", "key_passes", "prog_passes", "prog_carries")


def _value(totals: dict, minutes: float, num: str, den: str | None, min_den: float):
    if den is None:
        return totals.get(num, 0) * 90 / minutes if minutes else None
    if den.startswith("raw:"):
        # Already a rate in the source data; the named total says whether enough sits behind it.
        v = totals.get(num)
        return v if v is not None and totals.get(den[4:], 0) >= min_den else None
    d = totals.get(den, 0)
    return totals.get(num, 0) / d if d >= min_den else None


def metric_values(player: dict, metrics=METRICS) -> dict:
    return {key: _value(player["totals"], player["minutes"], num, den, min_den)
            for key, _, _, num, den, _, min_den, _ in metrics}


def _percentile(value, pool: list[float], lower_is_better: bool) -> tuple[float, int]:
    below = sum(v < value for v in pool)
    equal = sum(v == value for v in pool)
    pct = 100 * (below + 0.5 * equal) / len(pool)
    if lower_is_better:
        pct = 100 - pct
    better = sum((v < value) if lower_is_better else (v > value) for v in pool)
    return round(pct), better + 1


def _per90(v: float, minutes: float) -> str:
    return f"{v * 90 / minutes:.2f} per 90" if minutes else ""


def statsbomb_tiles(player: dict) -> list[list[str]]:
    t, m = player["totals"], player["minutes"]

    def g(k):
        return t.get(k, 0) or 0

    return [
        ["Minutes", f"{m:,}", f"{player['apps']} apps, {player['starts']} starts"],
        ["Non-penalty goals", str(int(g("np_goals"))),
         f"+{int(g('pen_goals'))} of {int(g('pens'))} penalties" if g("pens") else "no penalties taken"],
        ["Non-penalty xG", f"{g('np_xg'):.1f}", _per90(g("np_xg"), m)],
        ["Assists", str(int(g("assists"))), f"{int(g('key_passes'))} key passes"],
        ["Expected assists", f"{g('xa'):.1f}", _per90(g("xa"), m)],
        ["Progressive actions", str(int(g("prog_passes") + g("prog_carries"))),
         f"{int(g('prog_passes'))} passes, {int(g('prog_carries'))} carries"],
    ]


def profile(player: dict, pool_players: list[dict], pool_label: str, metrics=METRICS,
            category_order=CATEGORY_ORDER, tiles=statsbomb_tiles, total_keys=TOTAL_KEYS, pizza=PIZZA) -> dict:
    """Per-90 values, percentiles against same-role peers, and the most similar players.

    Source-agnostic: each data source passes its own metric list, category order and
    headline tiles, and its players in the same shape (id, name, group, minutes, totals).
    """
    group = player["group"]
    peers = [p for p in pool_players if p["group"] == group and p["minutes"] >= MIN_MINUTES]
    peer_values = {p["id"]: metric_values(p, metrics) for p in peers}
    mine = metric_values(player, metrics)

    rows = []
    for key, label, category, _, den, lower, min_den, definition in metrics:
        v = mine[key]
        pool = [pv[key] for pv in peer_values.values() if pv[key] is not None]
        row = {"key": key, "label": label, "category": category, "definition": definition,
               "value": None if v is None else round(v, 3), "is_ratio": den is not None,
               "lower_is_better": lower, "percentile": None, "rank": None, "pool_size": len(pool)}
        if v is not None and pool:
            row["percentile"], row["rank"] = _percentile(v, pool, lower)
        rows.append(row)

    return {
        "player": {k: player.get(k) for k in ("id", "name", "country", "team", "teams", "position", "minutes", "apps", "starts")},
        "role": GROUP_LABEL[group][0], "role_plural": GROUP_LABEL[group][1], "group": group,
        "comparison": {"description": f"{len(peers)} {GROUP_LABEL[group][1]} with {MIN_MINUTES}+ minutes in {pool_label}",
                       "players": len(peers), "min_minutes": MIN_MINUTES},
        "small_sample": player["minutes"] < MIN_MINUTES,
        "totals": {k: player["totals"].get(k, 0) for k in total_keys},
        "tiles": tiles(player),
        "category_order": category_order.get(group, category_order["CM"]),
        "metrics": rows,
        "pizza": [k for k in pizza if any(r["key"] == k for r in rows)],
        "similar": similar_players(player, peers, peer_values, mine, metrics),
    }


def similar_players(player: dict, peers: list[dict], peer_values: dict, mine: dict, metrics=METRICS, n: int = 5) -> list[dict]:
    """Nearest same-role players by cosine similarity of standardised per-90 profiles."""
    keys = [m[0] for m in metrics if m[4] is None]  # rate stats only: ratios are missing too often
    if len(peers) < 3:
        return []
    stats = {}
    for k in keys:
        vals = [peer_values[p["id"]][k] for p in peers]
        mean = sum(vals) / len(vals)
        sd = math.sqrt(sum((v - mean) ** 2 for v in vals) / len(vals))
        if sd > 0:
            stats[k] = (mean, sd)

    def vec(values):
        return [(values[k] - m) / sd for k, (m, sd) in stats.items()]

    def cos(a, b):
        na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
        return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0

    me = vec(mine)
    scored = [(cos(me, vec(peer_values[p["id"]])), p) for p in peers if p["id"] != player["id"]]
    scored.sort(key=lambda x: -x[0])
    return [{"id": p["id"], "name": p["name"], "team": p["team"], "position": p["position"],
             "minutes": p["minutes"], "similarity": round(score, 2)} for score, p in scored[:n]]


# ------------------------------------------------------------------ page

def render_page(competition: str, season_name: str, prof: dict, source: dict, method: str,
                maps: dict | None = None, breakdown: dict | None = None, home: str | None = None) -> str:
    """A self-contained HTML scouting report: no external scripts, fonts or images.

    `maps` (pitch locations) and `breakdown` (a signed value per action type) are
    optional, because not every source has them.
    """
    from datetime import date
    from importlib.resources import files

    for m in prof["metrics"]:
        m["unit"] = "%" if m["key"].endswith("_pct") else None
    payload = {"competition": competition, "season": season_name, "generated": date.today().isoformat(),
               "profile": prof, "source": source, "method": method, "maps": maps, "breakdown": breakdown,
               "home": home}
    # "</" would let a player name close the <script> block early.
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    template = files(__package__).joinpath("scouting_page.html").read_text(encoding="utf-8")
    return template.replace("/*__DATA__*/", blob)


def statsbomb_page(season: dict, player: dict, prof: dict, source: dict | None = None, home: str | None = None) -> str:
    method = (
        f"Every match of {season['competition']} {season['season']} ({season['matches']} matches) was processed from "
        "StatsBomb event data. Penalty shootouts are excluded, extra time is included. A player's role is the position "
        "they played most often. Percentiles rank each per-90 rate against the comparison group; for the two "
        "lower-is-better rates the scale is flipped so a high percentile is always good. A dash means too few attempts "
        "to rate fairly. Similarity is the cosine of standardised per-90 profiles, so it reflects style as well as volume."
    )
    maps = {"grid": [GRID_X, GRID_Y], "touch": player["touch"], "defence": player["defence"], "shots": player["shots"],
            "prog_passes": player["prog_passes"], "prog_carries": player["prog_carries"]}
    return render_page(season["competition"], season["season"], prof, source or SOURCE, method, maps=maps, home=home)


def page_path(competition: str, season_name: str, name: str):
    import re
    slug = re.sub(r"[^a-z0-9]+", "-", data.fold(f"{name} {competition} {season_name}")).strip("-")
    return data.CACHE / "reports" / f"scouting-{slug}.html"


# ------------------------------------------------------------------ entry point

def load_player(player_id: int, comp_id: int, season_id: int, progress=None) -> tuple[dict, dict, dict]:
    """(season, player, profile) for one player, building the season if needed."""
    season = build_season(comp_id, season_id, progress)
    player = next((p for p in season["players"] if p["id"] == player_id), None)
    if player is None:
        raise LookupError(f"Player {player_id} did not play in {season['competition']} {season['season']}. "
                          "Use find_players to get the right report_key.")
    if player["group"] == "GK":
        raise LookupError(f"{player['name']} is a goalkeeper. Goalkeeper scouting needs its own metrics "
                          "(shot-stopping, claiming, distribution) and is not covered yet.")
    prof = profile(player, season["players"], f"{season['competition']} {season['season']}")
    return season, player, prof
