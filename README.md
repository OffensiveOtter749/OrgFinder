# OrgFinder

**OSINT organisation mapping: build an interactive org chart of any company from public sources.
Free, open source, and it runs on your own computer.**

![Org chart view: departments, seniority tiers and the person inspector](docs/screenshot-chart.png)

In OSINT and reconnaissance work, one of the first questions about a company is *who works there, in which
team, at what level?* OrgFinder automates that first pass. Type a company name, a Wikidata ID or a LinkedIn
company URL: it collects people from Wikidata, Wikipedia, the company's own website and search-engine
results for public profiles, sorts every person by department and seniority, and draws a chart you can
explore, edit and export. Import your own CSV or JSON list to complete it.

- **Multi-source collection:** Wikidata (executives, founders, board), Wikipedia infoboxes in up to three
  languages, the company's leadership pages, and public profiles found by search engines.
- **Every finding is sourced:** each person links to the page it came from, so it can be checked.
- **Companies worldwide:** sources in the company's own language; job titles recognised in English,
  French, German, Spanish, Italian, Portuguese, Dutch, Japanese, Korean and Chinese.
- **Two views:** an org chart by department and seniority tier, and a radial graph with a focus mode.
- **Edit and enrich:** names, titles, departments, seniority, profile links, emails and notes. Add people by hand.
- **Import and export** CSV or JSON, with automatic deduplication, to feed your other tools.
- **OPSEC-friendly:** no API key, no account, no third-party platform that sees your targets or results.
  The server only listens on your computer, and charts stay in your browser.
- **Low noise:** queries are spaced and capped, `robots.txt` is respected, and LinkedIn pages are never
  fetched. An optional self-hosted **SearXNG** backend starts with one double-click.

![Graph view in the dark theme, focused on one department](docs/screenshot-graph.png)

## Use cases

- **Authorised red team and social-engineering assessments:** map the teams and roles a pretext could
  target, and measure a client's exposure.
- **Threat intelligence:** understand the structure of an organisation you track.
- **Due diligence and investigative research:** see who leads a company and how it is organised.
- **Your own organisation:** import your directory and get a chart you can explore and share.

See [Responsible use](#responsible-use) before mapping a company.

## Quick start

1. Download the zip for your system from the [Releases](../../releases) page and unzip it.
2. Double-click `OrgFinder.exe` on Windows, or start `OrgFinder` on macOS and Linux
   (details below).
3. Your browser opens. Click **Open the demo company** to look around, or type a company name and
   press Enter.

> **What to expect.** Public sources mostly list leadership and people with a public profile: often
> between 5% and 25% of a company's staff. For a complete chart, import your own directory.

## Data sources

| Source | What it brings | Setup |
|---|---|---|
| **Wikidata** | Current CEO, founders, chairperson, board members, notable employees, public photos | None |
| **Wikipedia** | CEO, founders, board and key people from company infoboxes, in up to 3 languages (English, plus the company's home language) | None |
| **Company website** | Names, titles and photos from the official leadership page, when it is readable | None |
| **Built-in web search** | Public LinkedIn profiles found by search engines (DuckDuckGo, Brave, Mojeek…), segmented by department | None |
| **SearXNG** *(optional)* | Same as above through your own metasearch instance: more stable for heavy use | Docker or Linux |
| **CSV / JSON import** | Your own directory, merged into the chart with deduplication | A file |

## Download & run

### Option A: ready-made package (recommended, no Python needed)

Download the zip for your system from the [Releases](../../releases) page, unzip it anywhere (not
inside the zip viewer), and start the program:

| System | File | How to start |
|---|---|---|
| Windows | `OrgFinder-windows.zip` | Double-click `OrgFinder.exe`. If Windows shows *Windows protected your PC*, click *More info → Run anyway* (the program is not code-signed). |
| macOS | `OrgFinder-macos.zip` | The first time, right-click `OrgFinder` → *Open*. If macOS refuses, open *System Settings → Privacy & Security → Open Anyway*. |
| Linux | `OrgFinder-linux.zip` | `./OrgFinder` in a terminal |

A browser tab opens by itself. Keep the program's window open while you use the app, and close it to
stop. The zip also holds a bilingual quick-start guide (`LISEZMOI - README.txt`), an example
directory to import (`exemple_annuaire.csv`) and the optional SearXNG files.

### Option B: from source, with the launcher (Python 3.10+)

Download or clone this repository, then:

| System | How to start |
|---|---|
| Windows | Double-click `OrgFinder.bat` |
| macOS | Double-click `OrgFinder.command` (the first time: right-click → *Open*), or run `sh orgfinder.sh` |
| Linux | `sh orgfinder.sh` |

The first start creates a private Python environment in `.venv` and installs the dependencies (about a
minute). Later starts take a few seconds. If Python is missing, the launcher says where to get it.

### Option C: from source, by hand

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip install -r requirements.txt
.venv/bin/python app.py                          # Windows: .venv\Scripts\python app.py
```

### Port already in use?

You don't need to do anything. If port 8000 is busy, OrgFinder picks the next free port
(8001, 8002…) and prints the address it is using:

```
  OrgFinder 1.1.0 running at http://127.0.0.1:8001 (port 8000 was busy)
```

You can also choose a port yourself: `python app.py --port 9000`.

| Option | Default | Purpose |
|---|---|---|
| `--port N` | `8000` | Preferred port (the next free one is used if it is busy) |
| `--host ADDR` | `127.0.0.1` | Bind address. Keep it local. |
| `--no-browser` | off | Don't open a browser tab |
| `--searxng-url URL` | `http://127.0.0.1:8080` | Default SearXNG URL shown in the app |

The same settings can come from environment variables: `ORGFINDER_PORT`, `ORGFINDER_HOST`,
`ORGFINDER_NO_BROWSER=1`, `ORGFINDER_SEARXNG_URL`. Two more control the built-in search:
`ORGFINDER_SEARCH_REGION` (default `us-en`, e.g. `fr-fr`) and `ORGFINDER_SEARCH_BACKENDS`.

## Using the app

0. **Demo:** *Open the demo company* (on the start screen and in the side panel) loads a fictional
   company with 40 people, without internet.
1. Type a company name (`Airbus`, `Siemens`, `Apple Inc.`), a LinkedIn company URL
   (`https://www.linkedin.com/company/acme-corp/`) or a Wikidata ID (`Q2311`), then press **Map**.
2. **Search** menu (next to the input). Choose where extra profiles come from:
   - **Auto** *(default)*: your SearXNG instance if it answers, otherwise the built-in search.
   - **Built-in**: always the built-in search.
   - **SearXNG**: only your instance.
   - **Off**: no web search. Wikidata, Wikipedia, the company website and imported files still work.
3. Explore the chart. Drag to pan, scroll to zoom, press `F` to fit. Click a department header to
   collapse it. **Chart** shows the hierarchy by department and seniority; **Graph** shows the same
   people as a network (dot size = seniority, click a department to focus on it).
4. The side panel shows an overview of the company (coverage, seniority, departments, sources). Click a
   department there to **focus** on it. Click a person to see their details and profile link, and to
   **edit** their name, title, department, seniority, profile URL, email and notes, or remove them.
5. **Filter** (`/`) by name, role, department, source or notes, or pick a department in the bar under
   the header.
6. **Add** creates a person by hand. Leave department and seniority on *Auto* to infer them from the title.
7. **Import** (or drag a file onto the chart) merges your directory into the chart. Try `sample_team.csv`.
   Importing after the demo starts a new chart: fictional and real data are never mixed.
8. **Export JSON / CSV** exports the chart, or only the filtered people while a filter is active.
   Exported files can be imported again.

The chart, your edits and your notes are saved in this browser and come back when you reopen the app.
**Clear chart** (in the side panel) starts over. The button at the top right switches between a light
and a dark theme.

**Deep search** (on by default, same menu) looks for as many people as possible: about 55 English and
French role keywords and up to 5 result pages, capped at 150 queries or 5 minutes. Untick it for a quick
map (28 queries, under a minute). On Windows, the app keeps the PC awake while a search is running. Mapping the same company again adds to what is already on the chart.

When Wikidata knows the company's headcount, the side panel shows what share of it you have mapped. No free
public source lists all employees of a company. For full coverage, import your directory (CSV or JSON).

Queries are spaced by a pause (0.5 s with SearXNG, 1 s with the built-in search). Search engines often
block repeated scripted queries. If that happens, the app stops after a few failed queries and a notice
under the header says so: wait a few hours, or set search to **Off** and rely on the other sources. SearXNG queries
engines from the same connection, so some of them may block it too.

## Optional: SearXNG

[SearXNG](https://docs.searxng.org/) is a free, self-hosted metasearch engine. It is optional. Use it
if you map companies often and want more stable search results. OrgFinder needs its **JSON output**
enabled, which `searxng/settings.yml` does for you.

### With Docker (Windows, macOS, Linux)

Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and start it. Then:

- **Windows:** double-click `searxng\start-searxng.bat`.
- **macOS / Linux:** run `sh searxng/start-searxng.sh`.

The script creates the container the first time (it downloads about 200 MB), starts it on later runs,
and waits until SearXNG answers. Then choose **Auto** or **SearXNG only** in the app's Search menu.

To do the same by hand, from the project folder:

macOS / Linux:
```bash
docker run -d --name searxng --restart unless-stopped \
  -p 127.0.0.1:8080:8080 \
  -v "$(pwd)/searxng:/etc/searxng" \
  -e SEARXNG_BASE_URL=http://127.0.0.1:8080/ \
  -e SEARXNG_SECRET="$(openssl rand -hex 32)" \
  searxng/searxng:latest
```

Windows PowerShell:
```powershell
docker run -d --name searxng --restart unless-stopped `
  -p 127.0.0.1:8080:8080 `
  -v "${PWD}\searxng:/etc/searxng" `
  -e SEARXNG_BASE_URL=http://127.0.0.1:8080/ `
  -e SEARXNG_SECRET=$(-join ((1..64) | % { '{0:x}' -f (Get-Random -Max 16) })) `
  searxng/searxng:latest
```

If port 8080 is taken, change `127.0.0.1:8080:8080` to e.g. `127.0.0.1:8090:8080` and set
`http://127.0.0.1:8090` in the app.

### Without Docker (Linux only)

SearXNG's [official installation script](https://docs.searxng.org/admin/installation-scripts.html)
installs it as a system service on Debian/Ubuntu, Arch or Fedora/RHEL. Run it as a normal user
with sudo rights, not as root:

```bash
git clone https://github.com/searxng/searxng.git ~/searxng-src
cd ~/searxng-src
sudo -H ./utils/searxng.sh install all
```

Then edit `/etc/searxng/settings.yml`:
- add `json` under `search: formats:`;
- set `server: limiter: false`;
- give `secret_key` a value from `openssl rand -hex 32`.

Restart the service as described in the SearXNG docs, and enter your instance's URL in the app.
SearXNG does not support Windows or macOS without Docker. On those systems, use the built-in search.

### Check it

Click **Test** in the Search menu, or run:

```bash
curl "http://127.0.0.1:8080/search?q=test&format=json"
```

You should get JSON. HTTP 403 means `json` is missing from `search.formats`.

If the JSON has no results, look at `unresponsive_engines` at the end: it names the engines that refuse
your connection (`timeout`, `access denied`, `too many requests`). One working engine is enough. To change
the list, edit **both** `keep_only` and `engines` in `searxng/settings.yml` (most engines are disabled by
default in SearXNG), then run `docker restart searxng`.

To stop or start SearXNG: `docker stop searxng`, `docker start searxng`. It also starts with Docker Desktop.

## Import format

Only a name is required. Headers are case-insensitive, and French headers work too.
CSV files can use comma, semicolon or tab separators, and UTF-8 or Excel/Windows-1252 encoding.

| Field | Accepted headers |
|---|---|
| name | `name`, `full name`, `nom` (or `first name` + `last name` / `prénom` + `nom de famille`) |
| role | `role`, `title`, `job title`, `position`, `poste`, `titre`, `fonction` |
| department | `department`, `dept`, `département`, `service`, `team`, `équipe`, `division` |
| seniority | `seniority`, `tier`, `level`, `niveau` (1–4 or a title) |
| url | `url`, `profile url`, `linkedin`, `link`, `lien` |
| source_url | `source url` (page where the person was found) |
| photo | `photo`, `photo url`, `image`, `avatar`, `picture` |
| snippet | `snippet`, `bio`, `summary`, `description`, `about` |
| email | `email`, `mail`, `courriel` (kept as given, never guessed) |
| notes | `notes`, `note`, `comments`, `commentaire`, `remarques` |

JSON can be a list of objects with the same keys, or `{"people": [...]}`. When department or
seniority is blank, it is inferred from the title.

## Classification (multilingual keywords)

| Tier | Meaning | Example titles |
|---|---|---|
| 1 | C-Suite / Founder / Chairperson | CEO, CTO, Chief …, Founder, Chairperson, Chair, Chairman, PDG, Directeur général |
| 2 | VP / Director / Board | VP, Vice President, Director, Directeur, Board Member, Vice Chair, Membre du conseil |
| 3 | Manager / Team Lead / Head of | Manager, Team Lead, Head of, Responsable, Chef de …, Principal, Staff Engineer |
| 4 | Individual Contributor / Other | Everything else |

Departments: Executive / C-Level, Engineering & IT, Product & Design, Sales & Marketing, People / HR,
Finance & Legal, and Other / General. English and French are covered in depth; common leadership titles
are also recognised in German, Spanish, Italian, Portuguese, Dutch, Japanese, Korean and Chinese. These are keyword guesses from job titles, not verified facts.

## Data notes

- **Wikidata** only covers notable people. Large companies are well documented; many SMEs have few or
  no people listed. CEO, chair and board entries with an end date are ignored. Founders are always shown.
- **Wikipedia and the company website** work for companies in any country that have a Wikidata entry.
  Infoboxes are written by volunteers and can be out of date. Each person links to the page they came from.
- **Company website**: at most 5 pages are read, with pauses, and `robots.txt` is respected. Sites that
  build their leadership page with JavaScript, or that refuse automated visits, give no results.
- Wikipedia and website results are kept in memory for 6 hours, so mapping a company again is fast.
- **Web search** results come from search-result headlines and snippets. OrgFinder never opens
  LinkedIn pages. Titles can be incomplete or out of date.

## Development

```bash
pip install -r requirements-dev.txt
python -m pytest            # offline: every network source is stubbed
python app.py --no-browser  # then open the printed address
```

The tests also run on GitHub for Windows, macOS and Linux (`.github/workflows/tests.yml`). See
[CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.

## Building the packages (maintainers)

`packaging/build.py` builds the package for the system it runs on: a single-file executable made with
PyInstaller, zipped with the quick-start guide, the example directory, the licence and the SearXNG
files.

```bash
pip install -r requirements.txt pyinstaller
python packaging/build.py          # -> dist/OrgFinder-<windows|macos|linux>.zip
```

`.github/workflows/release.yml` runs the same script on Windows, macOS and Linux and smoke-tests each
executable. Push a tag to attach the three zips to a GitHub Release:

```bash
git tag v1.1.0
git push origin v1.1.0
```

You can also run the workflow by hand from the **Actions** tab to get the zips as artifacts. D3 is
bundled in `static/vendor/`, so the interface itself needs no CDN.

## Project structure

```
├── app.py                        # FastAPI backend: Wikidata, Wikipedia, websites, web search, import, classification, dedup
├── requirements.txt
├── requirements-dev.txt          # + pytest, for the tests
├── OrgFinder.bat                 # Windows launcher (source version)
├── OrgFinder.command             # macOS launcher (source version)
├── orgfinder.sh                  # macOS / Linux launcher (source version)
├── sample_team.csv               # example directory to import
├── static/index.html             # single-file frontend (plain CSS + D3)
├── static/demo.json              # fictional demo company
├── static/vendor/                # D3 7.9.0 and its licence, bundled
├── searxng/settings.yml          # optional SearXNG config (JSON output enabled)
├── searxng/start-searxng.*       # one-click SearXNG start (Docker)
├── packaging/build.py            # builds the zip for the current system
├── packaging/QUICKSTART.txt      # bilingual guide shipped in the zip
├── packaging/orgfinder.ico       # Windows icon
├── tests/                        # offline test suite (pytest)
├── docs/                         # screenshots
├── .github/workflows/tests.yml   # runs the tests on every push
├── .github/workflows/release.yml # builds and tests the zips for each release
├── LICENSE
└── README.md
```

## Responsible use

OrgFinder is an OSINT tool for lawful, authorised work: mapping your own organisation, client
organisations that have authorised the engagement (with a written scope), and directories you are
entitled to process. Most people found through search are private individuals:

- Stay within the scope and rules of engagement agreed with your client.
- Respect the terms of service of the sites behind your search results. LinkedIn's terms prohibit
  automated scraping. OrgFinder only reads search-engine results and never fetches LinkedIn pages.
- If the GDPR applies to you, document your legal basis, keep exports only as long as needed,
  store them securely and delete them afterwards.
- Do not use the output for unsolicited contact, mass messaging, harassment, or targeting individuals
  outside an authorised engagement.
- Keep request volumes low. The built-in pauses and page limits are there for that.

## License

MIT (see `LICENSE`). Built with FastAPI (MIT), Uvicorn (BSD-3), Requests (Apache-2.0), ddgs (MIT), lxml (BSD-3),
and D3.js (ISC). SearXNG (AGPL-3.0) runs as a separate, optional program.
Wikidata content is CC0.
