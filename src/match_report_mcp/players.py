"""One way in to scouting reports, whichever source holds the player.

Each search hit carries a `report_key` naming its source, league, season and player:

    sb:<competition_id>:<season_id>:<player_id>   StatsBomb Open Data (event data)
    asa:<league>:<season>:<player_id>             American Soccer Analysis (MLS, NWSL)

Percentiles are only ever computed within one source and one league-season, because
the providers' xG and passing models differ.
"""
from __future__ import annotations

from . import asa, scouting


def seasons() -> dict:
    return {
        "statsbomb": [dict(s, source=scouting.SOURCE["name"]) for s in scouting.full_seasons()],
        "american_soccer_analysis": asa.seasons(),
        "min_minutes_for_comparison": scouting.MIN_MINUTES,
    }


def search(query: str, competition: str = "", progress=None) -> list[dict]:
    hits = [{
        "report_key": f"sb:{h['competition_id']}:{h['season_id']}:{h['player_id']}",
        "name": h["name"], "teams": h["teams"], "appearances": h["appearances"],
        "competition": h["competition"], "season": h["season"], "source": scouting.SOURCE["name"],
    } for h in scouting.search_players(query, competition, progress=progress)]
    hits += asa.search_players(query, competition)
    return sorted(hits, key=lambda h: h["season"][:4], reverse=True)


def load(report_key: str, progress=None) -> tuple[dict, str, object]:
    """(profile, html, default path) for a report_key from search()."""
    source, *rest = report_key.split(":")
    if source == "sb" and len(rest) == 3:
        comp_id, season_id, player_id = (int(x) for x in rest)
        season, player, prof = scouting.load_player(player_id, comp_id, season_id, progress)
        html = scouting.statsbomb_page(season, player, prof)
    elif source == "asa" and len(rest) == 3:
        league, season_name, player_id = rest
        season, player, prof = asa.load_player(league, season_name, player_id)
        html = asa.page(season, player, prof)
    else:
        raise LookupError(f"{report_key!r} is not a report_key. Use find_players to get one.")
    prof["source"] = (scouting.SOURCE if source == "sb" else asa.SOURCE)["name"]
    return prof, html, scouting.page_path(season["competition"], season["season"], player["name"])


def cli() -> None:
    """Command-line entry point: `scouting-report "segovia"`."""
    import argparse
    import sys
    from pathlib import Path

    ap = argparse.ArgumentParser(description="Build a scouting report page for a player.")
    ap.add_argument("player", help="player name, or part of it")
    ap.add_argument("--competition", default="", help="narrow to a league or season, e.g. 'mls 2025' or 'premier league'")
    ap.add_argument("--out", type=Path, help="where to write the HTML (default: current folder)")
    args = ap.parse_args()

    def show(i, n):
        print(f"\r  {i}/{n}", end="" if i < n else "\n", file=sys.stderr, flush=True)

    print("Searching...", file=sys.stderr)
    hits = search(args.player, args.competition, progress=show)
    if not hits:
        sys.exit("No player found. Run with a different spelling, or see the README for what is covered.")
    if len(hits) > 1:
        print("Several matches; narrow it down with more of the name or --competition (e.g. 'mls 2025'):", file=sys.stderr)
        for h in hits[:20]:
            print(f"  {h['name']:<28} {', '.join(h['teams'])[:32]:<34} {h['competition']} {h['season']}", file=sys.stderr)
        sys.exit(2)
    prof, html, default = load(hits[0]["report_key"], progress=show)
    out = args.out or Path.cwd() / default.name
    out.write_text(html, encoding="utf-8")
    print(out.resolve())


def compare(key_a: str, key_b: str, progress=None) -> dict:
    """Two profiles side by side, metric by metric, with caveats about fairness."""
    a, _, _ = load(key_a, progress)
    b, _, _ = load(key_b, progress)
    notes = []
    if a["source"] != b["source"]:
        notes.append("Different data sources with different models: only shared metrics are listed, "
                     "and their percentiles are not directly comparable.")
    if a["group"] != b["group"]:
        notes.append(f"Different roles: {a['player']['name']} is ranked among {a['role_plural']} and "
                     f"{b['player']['name']} among {b['role_plural']}.")
    b_rows = {m["key"]: m for m in b["metrics"]}
    rows = [{"key": m["key"], "label": m["label"], "category": m["category"],
             "a_value": m["value"], "a_percentile": m["percentile"],
             "b_value": b_rows[m["key"]]["value"], "b_percentile": b_rows[m["key"]]["percentile"]}
            for m in a["metrics"] if m["key"] in b_rows]
    def side(p):
        return {"player": p["player"], "role": p["role"], "source": p["source"], "comparison": p["comparison"]["description"]}
    return {"a": side(a), "b": side(b), "notes": notes, "metrics": rows}
