"""MCP server: football match and scouting reports from free data.

Match reports and most scouting come from StatsBomb Open Data; MLS and NWSL scouting
comes from American Soccer Analysis. Runs locally over stdio. All tools are read-only
against public data; the only thing written to disk is a cache of downloaded JSON and
the rendered reports.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Annotated

from pydantic import Field

import anyio
import requests

try:  # mcp 2.x
    from mcp.server.mcpserver import Context, Image, MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # mcp 1.x, where the same class was called FastMCP
    from mcp.server.fastmcp import FastMCP as MCPServer
    from mcp.server.fastmcp import Context, Image
    from mcp.server.fastmcp.exceptions import ToolError

from . import asa, data, players, report, scouting

INSTRUCTIONS = """\
Football (soccer) match analysis from StatsBomb Open Data: a free, curated sample of
about 4,000 matches (World Cups, Euros, Copa America, much of Messi's La Liga career,
single seasons of a few leagues, a lot of women's football). It is not a live feed and
most recent club matches are absent; when a match is missing, say so rather than
substituting another one.

Typical flow: find_matches -> match_report (image) or match_summary (numbers only).

Player scouting (list_scouting_seasons) has two sources, never mixed:
- StatsBomb Open Data, complete seasons only: 2015/16 La Liga, Premier League, Serie A
  and Ligue 1, and 2023/24 Liga F. Full event data, so pages include pitch maps. The
  first use of a season processes every match in it (a few seconds to a minute).
- American Soccer Analysis: every MLS season since 2013 and NWSL since 2016, including
  the current one. Season totals with ASA's own xG and goals added (g+); no pitch maps.
Flow: find_players -> scouting_report (an HTML page) or player_profile (numbers only),
passing the report_key from the search; compare_players puts two side by side, and
in_form_players lists who is playing best over the last few weeks of MLS or NWSL. Percentiles compare a player with others in the
same role, league-season and source; never compare percentiles across sources, since
the providers' models differ. If a player isn't in either source, say so plainly.
"""

server = MCPServer("match-report", instructions=INSTRUCTIONS)

HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def _index() -> list[dict]:
    try:
        return data.match_index()
    except requests.RequestException as exc:
        raise ToolError(f"Could not download the StatsBomb match index from GitHub: {exc}") from exc


def _analyse(match_id: int) -> dict:
    # ToolError is the only exception whose message reaches the model, so the two
    # failures a caller can act on (wrong id, no network) are translated into it.
    try:
        return report.analyse(match_id)
    except LookupError as exc:
        raise ToolError(str(exc)) from exc
    except requests.RequestException as exc:
        raise ToolError(f"Could not download match {match_id} from StatsBomb Open Data on GitHub: {exc}") from exc


def _words(query: str) -> list[str]:
    return data.fold(query).split()


@server.tool()
def list_competitions(
    query: Annotated[str, Field(description="Optional filter words, e.g. 'women' or 'la liga 2015'")] = "",
) -> dict:
    """List the competition-seasons that have free event data, with match counts.

    Use this to answer "what can I look at?" or to explain why a match was not found.
    """
    words = _words(query)
    counts = Counter((r["competition"], r["season"], r["gender"]) for r in _index())
    rows = [
        {"competition": c, "season": s, "gender": g, "matches": n}
        for (c, s, g), n in counts.items()
        if all(w in data.fold(f"{c} {s} {g}") for w in words)
    ]
    rows.sort(key=lambda r: (r["competition"], r["season"]))
    return {"total_matches": sum(r["matches"] for r in rows), "competitions": rows}


@server.tool()
def find_matches(
    query: Annotated[str, Field(description="Words that must all match: team names, year, competition, stage. E.g. 'argentina france 2022 final'")],
    limit: Annotated[int, Field(ge=1, le=100, description="Maximum matches to return")] = 20,
) -> dict:
    """Search for matches and get their match_id, teams, score, date and competition.

    Matching ignores case and accents. Team names are StatsBomb's ("Bayern Munich",
    "Spain Women's"). If several matches fit and the user's wording does not pick one,
    show the candidates and ask instead of guessing.
    """
    words = _words(query)

    def haystack(r):
        return data.fold(f"{r['home']} {r['away']} {r['competition']} {r['season']} {r['stage']} {r['date']} {r['gender']}")

    hits = [r for r in _index() if all(w in haystack(r) for w in words)]
    keep = ("match_id", "date", "home", "away", "home_score", "away_score", "competition", "season", "stage")
    return {"total_found": len(hits), "matches": [{k: r[k] for k in keep} for r in hits[:limit]]}


@server.tool()
def match_summary(
    match_id: Annotated[int, Field(description="StatsBomb match id from find_matches")],
) -> dict:
    """Headline numbers for one match: score, scorers with minutes, xG, shots, passing.

    Extra time is included; penalty shootouts are reported separately and excluded from
    goals, shots and xG. `score_matches_listing` is false if goals counted from events
    disagree with the official result, which should be mentioned to the user.
    """
    return report.summarise(_analyse(match_id))


@server.tool()
def match_shots(
    match_id: Annotated[int, Field(description="StatsBomb match id from find_matches")],
) -> dict:
    """Every shot in a match in order: player, minute, xG, outcome, type and location.

    Coordinates are StatsBomb's: x 0-120 towards the goal being attacked, y 0-80 across,
    so both teams' shots sit near x = 120. Shootout kicks are excluded.
    """
    return {"shots": report.shot_list(_analyse(match_id))}


@server.tool()
def match_report(
    match_id: Annotated[int, Field(description="StatsBomb match id from find_matches")],
    home_color: Annotated[str, Field(description="Hex colour for the home team, e.g. '#6CACE4'")] = report.DEFAULT_HOME,
    away_color: Annotated[str, Field(description="Hex colour for the away team, e.g. '#1D2A5B'")] = report.DEFAULT_AWAY,
) -> list:
    """Render a one-page match report image and return it with the numbers behind it.

    The image shows both passing networks, both shot maps, an xG race with goal markers
    and a stats comparison. The data has no kit colours, so pass each team's recognisable
    colour; the two must differ clearly and both must show on an off-white background
    (for a team in white, use its secondary colour). Each passing network covers one
    settled XI, from kick-off to that team's first substitution after half-time.

    Returns the PNG, the summary, and the path of a full-resolution copy on disk.
    """
    for label, value in (("home_color", home_color), ("away_color", away_color)):
        if not HEX.match(value):
            raise ToolError(f"{label} must be a hex colour like '#1D2A5B', got {value!r}")
    m = _analyse(match_id)
    colors = {"home": home_color, "away": away_color}
    out_dir = data.CACHE / "reports"
    full = out_dir / f"{report.slug(m)}.png"
    preview = out_dir / f"{report.slug(m)}-preview.png"
    report.render(m, colors, full, dpi=160)
    # Inline tool results have tight size limits in most clients, so a lighter copy
    # goes over the wire and the print-quality file stays on disk.
    report.render(m, colors, preview, dpi=90)
    summary = report.summarise(m)
    summary["full_resolution_png"] = str(full)
    return [Image(path=str(preview)), summary]


async def _in_thread(ctx, fn, *args):
    """Run slow, blocking work off the event loop and pass its progress to the client."""

    def progress(done: int, total: int) -> None:
        try:
            anyio.from_thread.run(ctx.report_progress, done, total)
        except Exception:  # progress is a courtesy; never let it fail the work
            pass

    try:
        return await anyio.to_thread.run_sync(lambda: fn(*args, progress=progress))
    except LookupError as exc:
        raise ToolError(str(exc)) from exc
    except requests.RequestException as exc:
        raise ToolError(f"Could not download the data: {exc}") from exc


@server.tool()
def list_scouting_seasons() -> dict:
    """The league seasons that player scouting reports can be built from, by source.

    For StatsBomb, `prepared` is true once a season has been processed, after which
    reports from it are instant.
    """
    try:
        return players.seasons()
    except requests.RequestException as exc:
        raise ToolError(f"Could not download the season list: {exc}") from exc


@server.tool()
async def find_players(
    query: Annotated[str, Field(description="Player name or part of it, e.g. 'kante', 'segovia' or 'aitana bonmati'")],
    ctx: Context,
    competition: Annotated[str, Field(description="Optional filter on league or season, e.g. 'mls 2025', 'premier league', 'nwsl', 'liga f'")] = "",
) -> dict:
    """Find a player in every season that supports scouting, newest first.

    Each hit has a `report_key` for scouting_report and player_profile, plus team,
    season and source. A player appears once per season (and once per league if they
    moved mid-season). Matching ignores case and accents. The first search downloads
    squad lists for the StatsBomb seasons (about a minute); later searches are quick.
    """
    hits = await _in_thread(ctx, players.search, query, competition)
    return {"total_found": len(hits), "players": hits[:25]}


@server.tool()
async def player_profile(
    report_key: Annotated[str, Field(description="report_key from find_players, e.g. 'asa:mls:2025:gpMOogB1Mz'")],
    ctx: Context,
) -> dict:
    """A player's season in numbers: per-90 rates, percentiles against same-role peers,
    and the five most similar players. Use for questions; use scouting_report for a page.

    Percentile 50 is the middle of the comparison group; `rank` is 1 for the best. A
    null percentile means too few attempts to rate. `small_sample` is true under 900
    minutes; `in_progress` is true for a season still being played.
    """
    prof, _, _ = await _in_thread(ctx, players.load, report_key)
    return prof


@server.tool()
async def scouting_report(
    report_key: Annotated[str, Field(description="report_key from find_players, e.g. 'sb:2:27:3961'")],
    ctx: Context,
) -> dict:
    """Build a one-page HTML scouting report and return its path with the numbers in it.

    The page shows season totals, a percentile profile ordered by what matters for the
    player's role, and the most similar players. StatsBomb pages add pitch maps (touches,
    defensive actions, shots, progressive passes and carries); American Soccer Analysis
    pages add a goals-added breakdown by action instead. It is one self-contained file
    with no external requests, so it can be opened locally, attached or published as-is.
    Goalkeepers are not supported yet.
    """
    prof, html, path = await _in_thread(ctx, players.load, report_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")
    return {"page": str(path), "url": path.as_uri(), "profile": prof}


@server.tool()
async def compare_players(
    report_key_a: Annotated[str, Field(description="report_key of the first player-season, from find_players")],
    report_key_b: Annotated[str, Field(description="report_key of the second player-season, from find_players")],
    ctx: Context,
) -> dict:
    """Two player-seasons side by side, metric by metric: per-90 value and percentile for each.

    Each percentile is against that player's own comparison group (role, league, season,
    source). Read `notes` before drawing conclusions: comparing across sources or roles
    is shown but flagged, because the numbers aren't on the same scale.
    """
    return await _in_thread(ctx, lambda progress=None: players.compare(report_key_a, report_key_b, progress))


@server.tool()
async def in_form_players(
    ctx: Context,
    league: Annotated[str, Field(description="'mls' or 'nwsl'")] = "mls",
    days: Annotated[int, Field(ge=7, le=120, description="Length of the window, ending at the latest played match")] = 35,
) -> dict:
    """Who is playing best right now: goals added per 90 above an average player in the
    same position, over the last few weeks of the current season (playoffs included).

    Short windows are noisy; mention the minutes behind a number. Each player also has a
    full-season report via find_players.
    """
    result = await _in_thread(ctx, lambda progress=None: asa.in_form(league, days))
    if not result:
        raise ToolError(f"No played {league.upper()} matches found for this season yet.")
    return result


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
