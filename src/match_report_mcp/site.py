"""Build a static website of scouting reports, for GitHub Pages or any static host.

    match-report-site --out _site

Writes one self-contained page per player-season, an index.json for search, and an
index.html that searches it in the browser, so the site needs no server. Only
outfield players with enough minutes to be in a comparison group get a page.
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import shutil
import sys
import time
from importlib.resources import files
from pathlib import Path

import requests

from . import asa, data, scouting

MARKER = ".match-report-site"
STATSBOMB_LOGO = ("https://raw.githubusercontent.com/statsbomb/open-data/master/img/"
                  "SB%20-%20Icon%20Lockup%20-%20Colour%20positive.png")


def _slug(*parts) -> str:
    return re.sub(r"[^a-z0-9]+", "-", data.fold(" ".join(str(p) for p in parts))).strip("-")


def _prepare(out: Path) -> None:
    # Only ever clear a folder this builder made, so a wrong --out can't wipe real files.
    if out.exists() and any(out.iterdir()) and not (out / MARKER).exists():
        sys.exit(f"{out} is not empty and was not made by match-report-site; pick an empty folder.")
    if (out / "p").exists():
        shutil.rmtree(out / "p")
    (out / "p").mkdir(parents=True, exist_ok=True)
    (out / "assets").mkdir(exist_ok=True)
    (out / MARKER).write_text("Built by match-report-site. Safe to delete.\n")
    (out / ".nojekyll").write_text("")  # serve files as they are, without a Jekyll build


def _entry(player: dict, prof: dict, competition: str, season: str, source: str, url: str, in_progress=False) -> dict:
    t = prof["totals"]
    row = {"id": player["id"], "n": player["name"], "t": player["team"], "c": competition, "s": season, "src": source,
           "pos": player["position"], "r": prof["group"], "m": player["minutes"],
           "g": t.get("np_goals", 0), "a": t.get("assists", 0), "u": url, "live": in_progress}
    if "gplus_above_total" in t:
        row["gp"] = round(t["gplus_above_total"], 2)
    return row


def _season_pages(out: Path, players: list[dict], profile_of, render, slug_parts) -> tuple[list[tuple], dict]:
    """Profile every eligible player first, so each page can link to its similar players' pages."""
    profiles = [(p, profile_of(p)) for p in players]
    urls = {p["id"]: f"p/{_slug(*slug_parts(p))}.html" for p, _ in profiles}
    for p, prof in profiles:
        for sim in prof["similar"]:
            sim["u"] = urls.get(sim["id"])
        (out / urls[p["id"]]).write_text(render(p, prof), encoding="utf-8")
    return profiles, urls


def build(out: Path, sources: list[str], min_minutes: int, log=print) -> dict:
    started = time.time()
    _prepare(out)
    index, counts, in_form = [], {}, None

    def eligible(players):
        return [p for p in players if p["group"] != "GK" and p["minutes"] >= min_minutes]

    if "statsbomb" in sources:
        try:
            resp = requests.get(STATSBOMB_LOGO, timeout=30)
            resp.raise_for_status()
            (out / "assets" / "statsbomb-logo.png").write_bytes(resp.content)
        except requests.RequestException as exc:
            # StatsBomb's terms require their logo on published analysis, so a site
            # without it must not go out.
            sys.exit(f"Could not download the StatsBomb logo, which their terms require on published pages: {exc}")
        source = dict(scouting.SOURCE, logo="../assets/statsbomb-logo.png")
        for meta in scouting.full_seasons():
            log(f"StatsBomb {meta['competition']} {meta['season']}...")
            season = scouting.build_season(meta["competition_id"], meta["season_id"])
            label = f"{season['competition']} {season['season']}"
            profiles, urls = _season_pages(
                out, eligible(season["players"]),
                lambda p: scouting.profile(p, season["players"], label),
                lambda p, prof: scouting.statsbomb_page(season, p, prof, source=source, home="../"),
                lambda p: (p["name"], season["competition"], season["season"], p["id"]))
            index += [_entry(p, prof, season["competition"], season["season"], "StatsBomb", urls[p["id"]])
                      for p, prof in profiles]
            counts[label] = len(profiles)

    if "asa" in sources:
        year = datetime.date.today().year
        current_mls_urls = {}
        for league, (competition, first) in asa.LEAGUES.items():
            for y in range(first, year + 1):
                try:
                    season = asa.load_season(league, str(y))
                except LookupError:
                    continue  # a season that hasn't started, or one ASA doesn't have
                log(f"American Soccer Analysis {competition} {y}...")
                profiles, urls = _season_pages(
                    out, eligible(season["players"]),
                    lambda p: asa.profile_for(season, p),
                    lambda p, prof: asa.page(season, p, prof, home="../"),
                    lambda p: (p["name"], competition, y, p["id"]))
                index += [_entry(p, prof, competition, str(y), "American Soccer Analysis", urls[p["id"]], season["in_progress"])
                          for p, prof in profiles]
                counts[f"{competition} {y}"] = len(profiles)
                if league == "mls" and y == year:
                    current_mls_urls = urls
        log("MLS form over the last five weeks...")
        in_form = asa.in_form("mls")
        if in_form:
            # Only players with a season page can be linked; the rest drop off the list.
            kept = []
            for p in in_form["players"]:
                if p["id"] in current_mls_urls:
                    kept.append(dict(p, u=current_mls_urls[p["id"]]))
            in_form["players"] = kept[:10]

    index.sort(key=lambda r: (data.fold(r["n"]), r["s"]))
    built = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    (out / "index.json").write_text(json.dumps({"built": built, "min_minutes": min_minutes, "in_form": in_form,
                                                "players": index}, ensure_ascii=False, separators=(",", ":")),
                                    encoding="utf-8")
    for template, name in (("site_index.html", "index.html"), ("site_compare.html", "compare.html"), ("site_404.html", "404.html")):
        (out / name).write_text(files(__package__).joinpath(template).read_text(encoding="utf-8"), encoding="utf-8")
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    return {"pages": len(index), "seasons": counts, "bytes": size, "seconds": round(time.time() - started)}


def main() -> None:
    ap = argparse.ArgumentParser(description="Build the static scouting-report website.")
    ap.add_argument("--out", type=Path, default=Path("_site"), help="output folder (default: _site)")
    ap.add_argument("--sources", default="statsbomb,asa", help="comma-separated: statsbomb, asa (default: both)")
    ap.add_argument("--min-minutes", type=int, default=scouting.MIN_MINUTES,
                    help=f"minimum minutes for a player to get a page (default: {scouting.MIN_MINUTES})")
    args = ap.parse_args()
    sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    unknown = set(sources) - {"statsbomb", "asa"}
    if unknown:
        sys.exit(f"Unknown source(s): {', '.join(sorted(unknown))}")
    result = build(args.out, sources, args.min_minutes, log=lambda m: print(m, file=sys.stderr, flush=True))
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
