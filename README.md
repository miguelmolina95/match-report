# match-report

Football match reports and player scouting reports from free data: [StatsBomb Open Data](https://github.com/statsbomb/open-data) and, for MLS and NWSL players, [American Soccer Analysis](https://www.americansocceranalysis.com).

- **Match reports:** both passing networks, both shot maps, an xG race chart and a stats comparison, as one image.
- **Scouting reports:** a player's season as a self-contained web page: percentiles against players in the same role, pitch maps or a value-by-action breakdown, and the most similar players.

Ask an AI assistant for "the 2022 World Cup final" and get this:

![Argentina v France, 2022 World Cup final](skills/match-report/example.png)

It ships two ways, built on the same code:

- **An MCP server** for any MCP client (Claude Code, Claude Desktop and others). Runs locally over stdio; nothing to host, no API key.
- **A Claude Code skill** for people who would rather drop a folder into their project.

## MCP server

Requires Python 3.10+.

```bash
pip install git+https://github.com/miguelmolina95/match-report
```

That puts a `match-report-mcp` command on your path. Register it with your client.

Claude Code:

```bash
claude mcp add --scope user match-report -- match-report-mcp
```

Claude Desktop, or any client that takes a JSON config:

```json
{
  "mcpServers": {
    "match-report": { "command": "match-report-mcp" }
  }
}
```

If the client cannot find the command, use its absolute path (`which match-report-mcp`).

### Tools

| Tool | What it does |
|---|---|
| `find_matches` | Search by team, year, competition or stage; returns match ids |
| `list_competitions` | What competition-seasons exist, with match counts |
| `match_summary` | Score, scorers and minutes, xG, shots, passing for one match |
| `match_shots` | Every shot with player, minute, xG, outcome and location |
| `match_report` | The report image, plus the summary and a full-resolution PNG path |
| `list_scouting_seasons` | The league seasons scouting works on, by source |
| `find_players` | Search by name across both sources; returns a `report_key` per season |
| `player_profile` | Per-90 rates, percentiles and similar players, as numbers |
| `scouting_report` | The scouting page, written to disk, plus the numbers in it |
| `compare_players` | Two player-seasons side by side, metric by metric, with fairness notes |
| `in_form_players` | Who is playing best over the last few weeks of MLS or NWSL |

All tools are read-only against public data. The server writes only to its cache, `~/.cache/match-report` (override with `MATCH_REPORT_CACHE`), which also holds the generated pages.

## Claude Code skill

Copy `skills/match-report` into `~/.claude/skills/` (all projects) or `.claude/skills/` (one project), and install its dependencies:

```bash
pip install requests matplotlib mplsoccer
```

The scripts also work on their own:

```bash
python3 skills/match-report/scripts/find_match.py argentina france 2022
```

```bash
python3 skills/match-report/scripts/match_report.py 3869685 --home-color "#6CACE4" --away-color "#1D2A5B"
```

## Scouting reports

A percentile only means something against a fair comparison group, so scouting works on complete league seasons, from two sources:

| Source | Leagues and seasons | What the page shows |
|---|---|---|
| StatsBomb Open Data | 2015/16 La Liga, Premier League, Serie A, Ligue 1; 2023/24 Liga F | Percentiles, pitch maps (touches, defensive actions, shots, progressive passes and carries), similar players |
| American Soccer Analysis | Every MLS season since 2013 and NWSL season since 2016, including the current one | Percentiles, goals added by action, similar players |

The two are never mixed: each page compares a player only with others from the same source, league and season, because the providers' xG and passing models differ. The page names its source.

The first StatsBomb report from a season downloads and processes every match in it, about 90 MB and a few seconds to a minute depending on your connection, then caches a small summary. The first player search also downloads StatsBomb squad lists for all five seasons, which takes about a minute once. American Soccer Analysis data is season totals, so a report needs only a handful of small requests; the current season is refreshed daily.

The page is a single HTML file with no external requests, so it opens offline and can be attached or published as it is. It works in light and dark mode and at phone width.

From a terminal, without an AI client:

```bash
scouting-report kante
```

```bash
scouting-report "aitana bonmati" --out bonmati.html
```

```bash
scouting-report segovia --competition "mls 2025"
```

How the profile is built:

- **Role** is the position a player played most often (for American Soccer Analysis, its own most-common position for the season), grouped into centre-backs, full-backs and wing-backs, central and defensive midfielders, wingers and attacking midfielders, and strikers. The page leads with the categories that matter for that role.
- **Percentiles** compare a player with everyone in the same role and league-season who played 900+ minutes. Players under 900 minutes still get a report, with a warning.
- **American Soccer Analysis numbers** cover the regular season only, so every player is measured over the same schedule. Penalties are removed from goals, shots and xG. Goals added (g+) is ASA's model of how much each action changed the chance of scoring and conceding; the page shows it per action against an average player in the same position.
- **Defending rates** in StatsBomb reports (pressures, counterpressures, tackles won, interceptions, recoveries) are adjusted to 50% possession, so a player on a dominant side isn't marked down for having less defending to do.
- **Progressive** passes and carries move the ball at least 25% and 10 m closer to goal; passes exclude set pieces.
- **Similar players** are the nearest in the same comparison group by cosine similarity of standardised per-90 rates, so they reflect style as well as volume.
- **Goalkeepers** are not covered yet; they need their own metrics.

## Website

`match-report-site` builds every scouting page as a static website: one self-contained page per outfield player-season with 900+ minutes, plus a search page that runs in the browser. There is no server to run.

The home page leads with the current MLS season:

- **In form:** goals added per 90 above an average player in the same position over the last five weeks of matches, playoffs included, for players with 360+ minutes in that window.
- **Season leaders:** total goals added above average over the regular season.

Every report has a pizza chart of the key percentiles, with a switch to bars for every metric. The compare page (`compare.html?a=…&b=…`) puts two player-seasons side by side as mirrored percentile bars, and flags comparisons across roles, league-seasons or data sources. Each report's similar players link straight to a comparison.

```bash
match-report-site --out _site
```

```bash
python3 -m http.server --directory _site 8000
```

The search page loads its player list with `fetch`, so open it through a local server like the one above rather than straight from disk. Pass `--sources asa` or `--sources statsbomb` to build from one source only.

The workflow in `.github/workflows/pages.yml` rebuilds the site daily and publishes it to GitHub Pages. To turn it on, set **Settings → Pages → Source** to **GitHub Actions** and run the workflow once. Finished seasons are cached between runs, so a daily build only refreshes the seasons still in progress.

Publishing the site means publishing analysis built on other people's data, so keep the attribution in place:

- **StatsBomb** pages must show the StatsBomb logo and be non-commercial, under their [user agreement](https://github.com/statsbomb/open-data/blob/master/LICENSE.pdf). The build downloads the logo from their repository and stops if it can't.
- **American Soccer Analysis** pages are shared under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), the licence of the data they're built from.

## Try it

- "Show me the match report for the 2022 World Cup final."
- "What women's competitions have data?"
- "Who had the better chances when Leverkusen beat Bayern 3-0 in 2024?"
- "Make a scouting report on Kanté's season at Leicester."
- "Which Serie A midfielders in 2015/16 played most like Pjanić?"
- "How did Telasco Segovia's 2026 season at Inter Miami compare with other MLS midfielders?"

## What it covers, and what it doesn't

StatsBomb Open Data is a curated free sample: about 80 competition-seasons and 4,000 matches, including World Cups, Euros, Copa América, much of Messi's La Liga career, single seasons of a few leagues and a lot of women's football. It is not a live feed, and most recent club matches are not in it.

## How the numbers are computed

- Goals are counted from events and cross-checked against the official result.
- Own goals count towards the score but carry no xG.
- Extra time is included. Penalty shootouts are reported separately and excluded from goals, shots and xG.
- Each passing network covers one settled XI: kick-off until that team's first substitution after half-time. A first-half replacement is swapped in.
- Pass links use the receiver named in the data.

## Known limits

- Players with the same average position overlap in the passing network.
- Name labels use the last word of a name, so some multi-word surnames are shortened.
- The skill's scripts and the server package carry separate copies of the data and rendering code, and the skill does not do scouting reports yet.
- Outside MLS and NWSL, scouting seasons are historical apart from Liga F 2023/24; current players in other leagues need data that is not open.
- American Soccer Analysis has no pitch locations, so its pages have no pitch maps.

## Attribution

Match reports and StatsBomb scouting pages use data provided by StatsBomb under their open-data licence, which asks that published work credits them and shows their logo. MLS and NWSL scouting pages use data from American Soccer Analysis, licensed [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/): credit them, and share anything built from that data under the same licence. Every image and page carries a footer naming its source. This project is not affiliated with StatsBomb or American Soccer Analysis.
