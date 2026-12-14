<p align="center"><img src="docs/banner.svg" alt="sharp-search. Passes bot checks. No browser."></p>

<p align="center"><a href="#install">Install</a> / <a href="#comparison">Comparison</a> / <a href="#how-it-works">How it works</a></p>

A minimal, fast and light MCP server that:

- Searches the web and fetches pages
- Passes bot checks
- Needs no browser and no API keys

This is a fork of [Belluxx/sharp-search](https://github.com/Belluxx/sharp-search). It adds:

- Page and search text wrapped in `<untrusted-web-content>` tags, from
  [upstream PR #5](https://github.com/Belluxx/sharp-search/pull/5)
- Elements hidden with an inline `display: none` or `visibility: hidden` style are dropped
- Long pages are read from one snapshot, so every chunk comes from the same download, and a page
  cut off at 2 MB says so
- Its own image, `ghcr.io/vchandrapati/sharp-search-mcp`, with pinned versions in the install
  commands, and a shared container setup
- PDFs, Word, PowerPoint and Excel files and EPUB books are read as text
- Reddit comments as a tree with authors and scores, GitHub files and READMEs, and Wikipedia
  articles without the site around them
- `#heading` after a URL reads just that section
- Pages are kept for 15 minutes, and requests to one site are spaced out
- Pages that refuse the fetch are read another way: papers from free copies or their record,
  Stack Exchange through its API, and any page from a stored copy (see
  [Reading pages another way](#reading-pages-another-way))
- API docs built by Redoc, Swagger UI and similar are read from their OpenAPI spec
- Search options for category, time range, language and page, and a chunk size for fetch
- Cleaner Markdown: inline code, numbered and nested lists, table headers, image alt text, LaTeX
  math, and repeated blocks dropped

## Comparison

These are the upstream author's measurements, made with an earlier version of sharp-search, and not
re-run for this fork. Results depend on the network: on one run from a home connection in Australia
(December 2026), this fork's `tests/bots.py` fetched 38 of its 61 pages, the same as version 1.3.0.

<picture>
  <source media="(max-width: 767px)" srcset="docs/bench-stacked.svg">
  <img src="docs/bench.svg" width="100%" alt="Bot-protected pages fetched, out of 64: Exa 69%, sharp-search 66%, Scrapling stealth 48%, mcp-searxng 38%, Scrapling HTTP 33%, wigolo 31%, DuckDuckGo MCP 23%, Fetch MCP 16%, open-webSearch 13%, Claude Code 13%, Playwright MCP 9%. Peak memory: Fetch MCP 94 MB, DuckDuckGo MCP 94 MB, open-webSearch 176 MB, sharp-search 235 MB, Scrapling HTTP 240 MB, Playwright MCP 773 MB, Scrapling stealth 1,226 MB, mcp-searxng 1,243 MB, wigolo 2,682 MB. Tool definition size in characters: sharp-search 974, Fetch MCP 1,161, Claude Code 2,024, Exa 2,430, open-webSearch 2,792, DuckDuckGo MCP 3,161, mcp-searxng 7,602, Playwright MCP 22,260, wigolo 36,043, Scrapling 49,861.">
</picture>

<details>
<summary>All results</summary>

| Server | Pages fetched | Search hits | Median fetch | Median search | Peak memory | Image | Tool definitions |
|---|--:|--:|--:|--:|--:|--:|--:|
| Exa <sub>hosted</sub> | 44/64 (69%) | 29/30 | 0.52 s | 0.70 s | – | – | 2,430 (2 tools) |
| **sharp-search** | **42/64 (66%)** | **30/30** | **0.95 s** | **0.92 s** | **235 MB** | **376 MB** | **974 (2 tools)** |
| Scrapling stealth <sub>headless browser</sub> | 31/64 (48%) | – | 6.68 s | – | 1,226 MB | 1,583 MB | 49,861 (17 tools) |
| mcp-searxng <sub>with FlareSolverr, headless browser</sub> | 24/64 (38%) | 29/30 | 2.42 s | 0.42 s | 1,243 MB | 1,218 MB | 7,602 (4 tools) |
| Scrapling HTTP | 21/64 (33%) | – | 0.34 s | – | 240 MB | 1,583 MB | 49,861 (17 tools) |
| wigolo <sub>headless browser</sub> | 20/64 (31%) | 7/30 | 3.67 s | 2.82 s | 2,682 MB | 2,242 MB | 36,043 (10 tools) |
| DuckDuckGo MCP | 15/64 (23%) | 0/30 | 0.22 s | 1.10 s | 94 MB | 193 MB | 3,161 (2 tools) |
| Fetch MCP | 10/64 (16%) | – | 0.48 s | – | 94 MB | 295 MB | 1,161 (1 tool) |
| open-webSearch | 8/64 (13%) | 26/30 | 0.45 s | 1.95 s | 176 MB | 598 MB | 2,792 (6 tools) |
| Claude Code <sub>built-in WebSearch and WebFetch</sub> | 8/64 (13%) | 24/30 | 2.18 s | 5.49 s | – | – | 2,024 (2 tools) |
| Playwright MCP <sub>headless browser</sub> | 6/64 (9%) | – | 0.82 s | – | 773 MB | 1,135 MB | 22,260 (25 tools) |

Search hits: queries, out of 30, with the expected page in the top 5 results.

</details>

## Install

Pull the image first (so the client doesn't time out on the first start while it downloads):

```sh
docker pull ghcr.io/vchandrapati/sharp-search-mcp:1.4.0
```

Claude Code:

```sh
claude mcp add -s user sharp-search -- docker run -i --rm ghcr.io/vchandrapati/sharp-search-mcp:1.4.0
```

Codex:

```sh
codex mcp add sharp-search -- docker run -i --rm ghcr.io/vchandrapati/sharp-search-mcp:1.4.0
```

Pi:

```sh
pi mcp add sharp-search --exposure direct -- docker run -i --rm ghcr.io/vchandrapati/sharp-search-mcp:1.4.0
```

For Cursor and VS Code, in one click: [![Install in Cursor](https://cursor.com/deeplink/mcp-install-dark.svg)](https://cursor.com/install-mcp?name=sharp-search&config=eyJjb21tYW5kIjoiZG9ja2VyIiwiYXJncyI6WyJydW4iLCItaSIsIi0tcm0iLCJnaGNyLmlvL3ZjaGFuZHJhcGF0aS9zaGFycC1zZWFyY2gtbWNwOjEuNC4wIl19) [![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_Server-0098FF?style=flat-square&logo=visualstudiocode&logoColor=white)](https://insiders.vscode.dev/redirect/mcp/install?name=sharp-search&config=%7B%22command%22%3A%22docker%22%2C%22args%22%3A%5B%22run%22%2C%22-i%22%2C%22--rm%22%2C%22ghcr.io%2Fvchandrapati%2Fsharp-search-mcp%3A1.4.0%22%5D%7D)

The commands pin a version. To update, change the version in them and pull the new image.

### One container for every session

The commands above start a container for each session of your MCP client. To run a single
container that all sessions share, start it in HTTP mode with [docker-compose.yml](docker-compose.yml):

```sh
docker compose up -d
```

Then add it to Claude Code:

```sh
claude mcp add -s user --transport http sharp-search http://127.0.0.1:8080/mcp
```

HTTP mode has no authentication, so the compose file publishes the port on `127.0.0.1` only. Don't
expose it to your network.

## How it works

![The agent calls server.py over MCP. search goes through SearXNG to search engines; fetch goes through fetch.py to websites, with bot checks solved in a Deno sandbox.](docs/how-it-works.svg)

- **search** asks a SearXNG instance inside the container, which queries several search engines at once and merges their results
- **fetch** requests the page with Safari's TLS fingerprint and returns it as Markdown
- **Bot checks**: challenge scripts run offline in happy-dom, sandboxed

## Tool options

search:

- `category`: `general` (default), `news`, `science` (papers, from arXiv, PubMed, OpenAlex,
  Semantic Scholar, Crossref and others) or `it`
- `time_range`: `day`, `week`, `month` or `year`
- `language`: a code such as `en` or `de-DE`
- `page`: a later page of results

fetch:

- `max_chars`: characters per chunk, from 1,000 to 40,000 (default)
- `#heading` after the URL, such as `#installation` or Wikipedia's `#Early_history`, reads only
  that section of the page
- A long page is read in chunks: pass the `offset` and `snapshot` given at the end of a chunk to
  get the next one.

## Reading pages another way

Some pages are read better another way than a fetch, and some refuse fetches. A note before the
page says when it was read another way.

- **PDFs** are turned into text, with a `[Page N]` line before each page. Up to 20 MB, and the
  first 500 pages.
- **Word, PowerPoint and Excel files and EPUB books** are turned into text: headings, lists and
  tables in documents, a section per slide, a table per sheet, and chapters in reading order.
- **Reddit threads** show their comments as a tree: author, score and text, replies nested.
- **GitHub** files are read from their raw copy, and a repository from its README.
- **Wikipedia** articles are read from Wikipedia's API, without the menus and language links.
- **arXiv PDFs** are read from arXiv's HTML version when there is one, which keeps tables and math.
- **Stack Exchange questions** (Stack Overflow, Super User and the others) are read through the
  Stack Exchange API: the question, then the accepted answer and the others by score.
- **Papers whose page refuses the fetch** (publishers, SSRN, bioRxiv, ResearchGate): the DOI is
  found from the address, or from Crossref. Then the full text comes from Europe PMC or a free copy
  that OpenAlex lists, such as a preprint or a repository's copy. Failing that, a stored copy of the
  page, or else the paper's record: authors, venue, abstract and links to free copies.
- **Any page that refuses the fetch** is read from the Internet Archive's most recent stored copy,
  with its date.
- **API docs** built by Redoc, Swagger UI, RapiDoc, Stoplight Elements or Scalar load their content
  from an OpenAPI or Swagger spec. fetch reads the spec and lists the endpoints. Append
  `#METHOD /path` to the page's URL, such as `#GET /pets/{id}`, for one endpoint's parameters,
  request body and responses. A spec fetched directly is shown the same way.

These ways send the page's URL, or a paper's DOI, to other services: the Stack Exchange API,
GitHub's API, Crossref, OpenAlex, Europe PMC and the Internet Archive.

A page read in the last 15 minutes comes from memory, and requests to one site are at least half
a second apart. A site that answers 429 (too many requests) is left alone for as long as it asks.

None of these services needs an API key. OpenAlex and the Stack Exchange API have small free
daily limits for requests without a key, shared by everyone on your IP address.

### Settings

`SHARP_SEARCH_WORKERS` sets how many tool calls run at once (default 4, at most 32). A shared
container may want more: `docker run -i --rm -e SHARP_SEARCH_WORKERS=8 <image>`.

## Blocked pages

A fetch sends requests as Safari. If a site blocks it, it is fetched again as the link previews
of Slack and iMessage. To skip those retries, add `--no-fallbacks`:

```sh
docker run -i --rm ghcr.io/vchandrapati/sharp-search-mcp:1.4.0 --no-fallbacks
```

## Security stuff

- fetch only connects to public IPs, including after redirects, so it can't reach localhost or your
  LAN.
- Bot-check scripts run in [happy-dom](https://github.com/capricorn86/happy-dom), inside a Deno
  sandbox with no file, process or network access + a time and memory limit.
- Pages can hold instructions meant for the agent (prompt injection). fetch returns page text as
  it is, without a model in between, so search results and pages are wrapped in
  `<untrusted-web-content>` tags and elements hidden by an inline style are dropped. That helps the
  model tell the page from the server's own text, but it doesn't stop prompt injection. Be careful
  when the agent also has shell access or credentials.

For extra hardening:

```sh
docker run -i --rm --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges --memory 512m ghcr.io/vchandrapati/sharp-search-mcp:1.4.0
```
