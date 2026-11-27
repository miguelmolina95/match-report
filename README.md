# match-report

Football match reports and player scouting reports from [StatsBomb Open Data](https://github.com/statsbomb/open-data).

- **Match reports:** both passing networks, both shot maps, an xG race chart and a stats comparison, as one image.
- **Scouting reports:** a player's season as a self-contained web page: percentiles against players in the same role, pitch maps and the most similar players.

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
| `list_scouting_seasons` | The complete league seasons scouting works on |
| `find_players` | Search by name; returns the ids a scouting report needs |
| `player_profile` | Per-90 rates, percentiles and similar players, as numbers |
| `scouting_report` | The scouting page, written to disk, plus the numbers in it |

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

A percentile only means something against a fair comparison group, so scouting works on complete league seasons. StatsBomb Open Data has five:

| League | Season |
|---|---|
| La Liga | 2015/16 |
| Premier League | 2015/16 |
| Serie A | 2015/16 |
| Ligue 1 | 2015/16 |
| Liga F | 2023/24 |

The first report from a season downloads and processes every match in it, about 90 MB and a few seconds to a minute depending on your connection, then caches a small summary. The first player search also downloads squad lists for all five seasons, which takes about a minute once.

The page is a single HTML file with no external requests, so it opens offline and can be attached or published as it is. It works in light and dark mode and at phone width.

From a terminal, without an AI client:

```bash
scouting-report kante
```

```bash
scouting-report "aitana bonmati" --out bonmati.html
```

How the profile is built:

- **Role** is the position a player played most often, grouped into centre-backs, full-backs and wing-backs, central and defensive midfielders, wingers and attacking midfielders, and strikers. The page leads with the categories that matter for that role.
- **Percentiles** compare a player with everyone in the same role and league-season who played 900+ minutes. Players under 900 minutes still get a report, with a warning.
- **Defending rates** (pressures, counterpressures, tackles won, interceptions, recoveries) are adjusted to 50% possession, so a player on a dominant side isn't marked down for having less defending to do.
- **Progressive** passes and carries move the ball at least 25% and 10 m closer to goal; passes exclude set pieces.
- **Similar players** are the nearest in the same comparison group by cosine similarity of standardised per-90 rates, so they reflect style as well as volume.
- **Goalkeepers** are not covered yet; they need their own metrics.

## Try it

- "Show me the match report for the 2022 World Cup final."
- "What women's competitions have data?"
- "Who had the better chances when Leverkusen beat Bayern 3-0 in 2024?"
- "Make a scouting report on Kanté's season at Leicester."
- "Which Serie A midfielders in 2015/16 played most like Pjanić?"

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
- Scouting seasons are historical apart from Liga F 2023/24; current players need data that is not open.

## Attribution

Data is provided by StatsBomb under their open-data licence, which asks that published work credits them and shows their logo. The report image carries a "Data: StatsBomb Open Data" footer. This project is not affiliated with StatsBomb.
