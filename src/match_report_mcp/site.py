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
    return {"n": player["name"], "t": player["team"], "c": competition, "s": season, "src": source,
            "pos": player["position"], "r": prof["group"], "m": player["minutes"],
            "g": t.get("np_goals", 0), "a": t.get("assists", 0), "u": url, "live": in_progress}


def build(out: Path, sources: list[str], min_minutes: int, log=print) -> dict:
    started = time.time()
    _prepare(out)
    index, counts = [], {}

    if "statsbomb" in sources:
        logo = None
        try:
            resp = requests.get(STATSBOMB_LOGO, timeout=30)
            resp.raise_for_status()
            (out / "assets" / "statsbomb-logo.png").write_bytes(resp.content)
            logo = "../assets/statsbomb-logo.png"
        except requests.RequestException as exc:
            # StatsBomb's terms require their logo on published analysis, so a site
            # without it must not go out.
            sys.exit(f"Could not download the StatsBomb logo, which their terms require on published pages: {exc}")
        source = dict(scouting.SOURCE, logo=logo)
        for meta in scouting.full_seasons():
            log(f"StatsBomb {meta['competition']} {meta['season']}...")
            season = scouting.build_season(meta["competition_id"], meta["season_id"])
            label = f"{season['competition']} {season['season']}"
            n = 0
            for player in season["players"]:
                if player["group"] == "GK" or player["minutes"] < min_minutes:
                    continue
                prof = scouting.profile(player, season["players"], label)
                name = _slug(player["name"], season["competition"], season["season"], player["id"]) + ".html"
                (out / "p" / name).write_text(scouting.statsbomb_page(season, player, prof, source=source, home="../"),
                                              encoding="utf-8")
                index.append(_entry(player, prof, season["competition"], season["season"], "StatsBomb", f"p/{name}"))
                n += 1
            counts[label] = n

    if "asa" in sources:
        year = datetime.date.today().year
        for league, (competition, first) in asa.LEAGUES.items():
            for y in range(first, year + 1):
                try:
                    season = asa.load_season(league, str(y))
                except LookupError:
                    continue  # a season that hasn't started, or one ASA doesn't have
                log(f"American Soccer Analysis {competition} {y}...")
                n = 0
                for player in season["players"]:
                    if player["group"] == "GK" or player["minutes"] < min_minutes:
                        continue
                    prof = asa.profile_for(season, player)
                    name = _slug(player["name"], competition, y, player["id"]) + ".html"
                    (out / "p" / name).write_text(asa.page(season, player, prof, home="../"), encoding="utf-8")
                    index.append(_entry(player, prof, competition, str(y), "American Soccer Analysis", f"p/{name}",
                                        season["in_progress"]))
                    n += 1
                counts[f"{competition} {y}"] = n

    index.sort(key=lambda r: (data.fold(r["n"]), r["s"]))
    built = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    (out / "index.json").write_text(json.dumps({"built": built, "min_minutes": min_minutes, "players": index},
                                               ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    page = files(__package__).joinpath("site_index.html").read_text(encoding="utf-8")
    (out / "index.html").write_text(page, encoding="utf-8")
    shutil.copy(out / "index.html", out / "404.html")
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
