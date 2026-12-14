"""Other ways to read a page than fetching it: site APIs, and free copies of papers when a publisher refuses.

read() is what the fetch tool calls. It keeps pages for CACHE_SECONDS, and a #fragment after the
address picks one section of the page, or one endpoint of API docs. Before fetching, it reads Stack Exchange questions through the
Stack Exchange API, and an arXiv PDF from arXiv's HTML version. When a fetch is refused and the page
is a paper with a DOI, it reads the full text from Europe PMC or a free copy that OpenAlex lists.
Then, for any refused page, it reads the Internet Archive's stored copy. A paper with none of these
gets its record and abstract. Every request still goes through fetch.load, so the same
public-address checks apply. No API needs a key.
"""

import base64
import datetime
import difflib
import json
import re
import time
import threading
from collections import OrderedDict
from urllib.parse import quote, unquote, urldefrag, urlsplit

import lxml.etree
from curl_cffi import requests

import apispec
import fetch

# Seconds for each API request, and for each free copy of a paper that is tried. Europe PMC takes up
# to a minute to send a full text. Everything after a refused fetch shares PAPER_SECONDS.
API_SECONDS = 15
FULL_TEXT_SECONDS = 45
COPY_SECONDS = 20
PAPER_SECONDS = 75
# APIs refuse requests that don't say what they come from.
AGENT = "sharp-search (+https://github.com/Vchandrapati/sharp-search)"
COPIES = 3
STORED_SECONDS = 30
# API specs can run to many MB. The last few are kept, for looking up one endpoint after another.
MAX_SPEC_BYTES = 20 << 20
KEPT_SPECS = 4
# A page fetched again within this time comes from memory: faster, and gentler on the site and on
# the free API limits. Different #fragments of one page share it.
CACHE_SECONDS = 15 * 60
KEPT_PAGES = 32
ENDPOINT = re.compile(r"(get|put|post|delete|options|head|patch|trace)\s+(/\S*)", re.I)
# Less text than this from a free copy is a landing page, not the paper.
FULL_TEXT = 3000
MAX_AUTHORS = 10
MATHML = "{http://www.w3.org/1998/Math/MathML}math"

DOI = re.compile(r"\b(10\.\d{4,9}/[^\s?#&\"'<>]+)")
# What follows a DOI in some sites' addresses, and is not part of it.
DOI_SUFFIX = re.compile(r"(v\d+)?(\.full(\.pdf|-text)?|\.abstract|\.pdf|/(full|abstract|pdf|epdf|html|fulltext))*/?$", re.I)
STACK_EXCHANGE = re.compile(r"(^|\.)(stackoverflow\.com|superuser\.com|serverfault\.com|askubuntu\.com|mathoverflow\.net|stackapps\.com|stackexchange\.com)$")
# Errors that a copy elsewhere can't help with.
FINAL = ("not a public address", "not an http(s) URL", "could not resolve", "not a text page", "PDF", "HTTP 404", "HTTP 410")


pages = OrderedDict()
pages_lock = threading.Lock()


def read(address):
    """The page at `address` as {"url", "title", "text"}, with "note" when it was read another way than fetching it."""
    base, fragment = urldefrag(address)
    with pages_lock:
        kept = pages.get(base)
        if kept and time.monotonic() - kept[0] < CACHE_SECONDS:
            pages.move_to_end(base)
            page = kept[1]
        else:
            page = None
    if page is None:
        page = read_page(base)
        with pages_lock:
            pages[base] = (time.monotonic(), page)
            while len(pages) > KEPT_PAGES:
                pages.popitem(last=False)
    return focus(page, base, unquote(fragment).strip())


def focus(page, base, fragment):
    """The part of the page that the #fragment asks for: one endpoint of API docs, or the section under a
    heading. Otherwise the whole page."""
    wanted = ENDPOINT.fullmatch(fragment)
    if wanted and page.get("spec_source"):
        try:
            spec = load_spec(page["spec_source"])
        except fetch.Unreadable:
            spec = None
        if spec:
            method, path = wanted[1].upper(), wanted[2]
            text = apispec.endpoint(spec, method, path) or f"This API has no endpoint {method} {path}.\n\n" + page["text"]
            return {**page, "url": f"{base}#{method} {path}", "text": text}
    # Only a fragment that could name a heading: not a route such as #!/home or a text fragment.
    if not re.fullmatch(r"[\w .,'()-]+", fragment):
        return page
    part = section(page["text"], fragment)
    if part:
        return {**page, "url": f"{base}#{fragment}", "text": part}
    note = f"No heading matches #{fragment}, so this is the whole page"
    return {**page, "note": f"{page['note']}. {note}" if page.get("note") else note}


def slug(text):
    """A heading as sites write it in an anchor: lower case, words joined by -. Wikipedia's _ counts as a space."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text).replace("_", " ").lower()
    return re.sub(r"[\s-]+", "-", re.sub(r"[^\w\s-]", "", text)).strip("-")


def section(text, fragment):
    """The section under the heading that `fragment` names, down to the next heading at its level or above."""
    wanted = slug(fragment)
    if not wanted:
        return None
    lines = text.split("\n")
    headings, code = [], False
    for number, line in enumerate(lines):
        if line.startswith("```"):
            code = not code
        elif not code and (match := re.match(r"(#{1,6}) +(.+)", line)):
            headings.append((number, len(match[1]), slug(match[2])))
    # The exact heading, else the first that starts with the fragment, as a short anchor often does.
    found = next((heading for heading in headings if heading[2] == wanted), None) or \
        next((heading for heading in headings if len(wanted) >= 3 and heading[2].startswith(wanted)), None)
    if not found:
        return None
    start, level, _ = found
    end = next((number for number, depth, _ in headings if number > start and depth <= level), len(lines))
    return "\n".join(lines[start:end]).strip()


def read_page(address):
    """The page at `address`, with no #fragment."""
    for route in (stack_exchange, arxiv_html, github, wikipedia):
        try:
            page = route(address)
        except fetch.Unreadable:
            page = None
        if page:
            return page
    try:
        page = fetch.fetch(address)
        try:
            docs = api_docs(address, page)
        except fetch.Unreadable:
            docs = None
        return docs or page
    except fetch.Unreadable as error:
        if any(final in str(error) for final in FINAL):
            raise
        refusal = error
    page = paper(address, refusal)
    if page and not page.get("record"):
        return page
    # A stored copy of the whole page beats a paper's record.
    try:
        copy = wayback(address, refusal)
    except fetch.Unreadable:
        copy = None
    if copy:
        return copy
    if page:
        return page
    raise refusal


def get(address, seconds=API_SECONDS, deadline=None):
    """The body of an API response, within `seconds` and before `deadline`."""
    end = time.monotonic() + seconds
    if deadline is not None:
        end = min(end, deadline)
    for attempt in range(2):
        if end - time.monotonic() < 1:
            raise fetch.Unreadable("could not load the page: timed out")
        try:
            with requests.Session(headers={"user-agent": AGENT}) as session:
                return fetch.load(session, end, "GET", address)[3]
        except fetch.Unreadable as error:
            # APIs are sometimes briefly overloaded: one more try.
            if attempt or not re.search(r"HTTP 50[234]$", str(error)):
                raise
            time.sleep(2)


def get_json(address, deadline=None):
    try:
        return json.loads(get(address, deadline=deadline))
    except ValueError:
        raise fetch.Unreadable("the API returned an invalid response") from None


def host(address):
    try:
        return (urlsplit(address).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def html_text(html):
    return fetch.page_text(f"<html><body>{html}</body></html>".encode(), "https://stackoverflow.com/", "utf-8")[1]


# MARK: Stack Exchange


def stack_exchange(address):
    site = host(address)
    if not STACK_EXCHANGE.search(site) or site.startswith("meta."):
        return None
    path = urlsplit(address).path
    if match := re.match(r"/(?:questions|q)/(\d+)", path):
        question_id = match[1]
    elif match := re.match(r"/(?:a|answers)/(\d+)", path):
        found = get_json(f"https://api.stackexchange.com/2.3/answers/{match[1]}?site={site}").get("items") or []
        if not found:
            return None
        question_id = found[0]["question_id"]
    else:
        return None
    api = "https://api.stackexchange.com/2.3/questions/{}?site={}&filter=withbody"
    questions = get_json(api.format(question_id, site)).get("items") or []
    if not questions:
        return None
    question = questions[0]
    answers = get_json(f"https://api.stackexchange.com/2.3/questions/{question_id}/answers?site={site}&filter=withbody&sort=votes&pagesize=10").get("items") or []
    answers.sort(key=lambda answer: (not answer.get("is_accepted"), -answer.get("score", 0)))
    title = html_text(question.get("title", ""))
    asked = f"Asked by {(question.get('owner') or {}).get('display_name', 'unknown')} · score {question.get('score', 0)} · {question.get('answer_count', 0)} answers"
    if question.get("tags"):
        asked += " · tags: " + ", ".join(question["tags"])
    parts = [asked, html_text(question.get("body", ""))]
    for answer in answers:
        label = "Accepted answer" if answer.get("is_accepted") else "Answer"
        author = (answer.get("owner") or {}).get("display_name", "unknown")
        parts.append(f"## {label} by {author} (score {answer.get('score', 0)})\n\n{html_text(answer.get('body', ''))}")
    if question.get("answer_count", 0) > len(answers):
        parts.append(f"[{question['answer_count'] - len(answers)} lower-voted answers left out]")
    return {"url": question.get("link") or address, "title": title, "text": "\n\n".join(parts),
            "note": "Read through the Stack Exchange API"}


# MARK: GitHub and Wikipedia


def github(address):
    """A file on GitHub from its raw copy, and a repository from its README: their pages show little of either."""
    if host(address) != "github.com":
        return None
    parts = [part for part in urlsplit(address).path.split("/") if part]
    if len(parts) >= 5 and parts[2] == "blob":
        raw = "https://raw.githubusercontent.com/" + "/".join(parts[:2] + parts[3:])
        page = fetch.fetch(raw)
        name = parts[-1]
        text = page["text"] if re.search(r"\.(md|markdown|txt|rst)$", name, re.I) or not page["text"].strip() else f"```\n{page['text'].rstrip()}\n```"
        return {"url": address, "title": "/".join(parts[4:]), "text": text, "note": f"Read the raw file at {raw}"}
    if len(parts) == 2 or (len(parts) == 4 and parts[2] == "tree"):
        found = get_json(f"https://api.github.com/repos/{parts[0]}/{parts[1]}/readme" + (f"?ref={parts[3]}" if len(parts) == 4 else ""))
        try:
            readme = base64.b64decode(found.get("content") or "").decode("utf-8", errors="replace").strip()
        except (ValueError, AttributeError):
            return None
        if not readme:
            return None
        return {"url": address, "title": f"{parts[0]}/{parts[1]}", "text": readme,
                "note": "Read the repository's README through the GitHub API. Fetch a folder or file's address for more"}
    return None


def wikipedia(address):
    """A Wikipedia article from Wikipedia's API, without the menus and the hundreds of links to other languages."""
    site = host(address).replace(".m.wikipedia.org", ".wikipedia.org")
    if not site.endswith(".wikipedia.org") or not (match := re.match(r"/wiki/([^?#]+)", urlsplit(address).path)):
        return None
    api = f"https://{site}/api/rest_v1/page/html/"
    page = fetch.fetch(api + match[1])
    if not page["text"].strip():
        return None
    # The API's links are relative to the API's address, not the article's.
    return {**page, "url": address, "text": page["text"].replace(f"]({api}", f"](https://{site}/wiki/"), "note": "Read through Wikipedia's API"}


# MARK: arXiv


def arxiv_html(address):
    """arXiv's HTML version of a paper reads better than its PDF: tables stay tables and math stays LaTeX."""
    if host(address) != "arxiv.org" or not (match := re.match(r"/pdf/([\w./-]+?)(?:\.pdf)?/?$", urlsplit(address).path)):
        return None
    page = fetch.fetch(f"https://arxiv.org/html/{match[1]}")
    # Papers without an HTML version answer with a short page that says so.
    if len(page["text"]) < FULL_TEXT or "HTML is not available" in page["text"][:2000]:
        return None
    return {**page, "note": f"Read arXiv's HTML version of {address}"}


# MARK: API docs

specs = OrderedDict()
specs_lock = threading.Lock()


def api_docs(address, page):
    """The index of an API spec, when the page is API docs that load a spec or is a spec itself."""
    source = page.get("spec")
    if not source and page.get("spec_script"):
        with requests.Session(impersonate="safari") as session:
            _, _, charset, script, _ = fetch.load(session, time.monotonic() + API_SECONDS, "GET", page["spec_script"])
        source = apispec.find_in_script(script.decode(charset or "utf-8", errors="replace"), page["url"])
    if source:
        spec = load_spec(source)
    else:
        source = page["url"]
        spec = apispec.parse(page["text"]) if page["text"][:1] in "{[" or re.match(r"\s*(openapi|swagger)\s*:", page["text"]) else None
        if spec:
            keep_spec(source, spec)
    if not spec:
        return None
    title = page.get("title") or apispec.clip((spec.get("info") or {}).get("title") or "", 200)
    return {"url": address, "title": title, "text": apispec.index(spec, address), "spec_source": source, "note": f"Read from the API spec at {source}"}


def load_spec(address):
    with specs_lock:
        if address in specs:
            specs.move_to_end(address)
            return specs[address]
    # Docs sites are often behind the same bot checks as their pages.
    with requests.Session(impersonate="safari") as session:
        _, _, charset, body, _ = fetch.load(session, time.monotonic() + STORED_SECONDS, "GET", address, limit=MAX_SPEC_BYTES)
    spec = apispec.parse(body.decode(charset or "utf-8", errors="replace"))
    if spec:
        keep_spec(address, spec)
    return spec


def keep_spec(address, spec):
    with specs_lock:
        specs[address] = spec
        while len(specs) > KEPT_SPECS:
            specs.popitem(last=False)


# MARK: Stored copies


def wayback(address, refusal):
    """The Internet Archive's most recent copy of the page. It can be months or years old, so the note gives its date."""
    deadline = time.monotonic() + STORED_SECONDS
    found = get_json(f"https://archive.org/wayback/available?url={quote(address, safe='')}", deadline)
    closest = ((found or {}).get("archived_snapshots") or {}).get("closest") or {}
    stamp = str(closest.get("timestamp") or "")
    if not closest.get("available") or str(closest.get("status")) != "200" or not re.fullmatch(r"\d{14}", stamp):
        return None
    # id_ asks for the page as it was saved, without the Archive's toolbar and rewritten links.
    page = fetch.fetch(f"https://web.archive.org/web/{stamp}id_/{address}", timeout=max(5, deadline - time.monotonic()))
    if not page["text"].strip():
        return None
    saved = datetime.datetime.strptime(stamp, "%Y%m%d%H%M%S").strftime("%d %B %Y")
    return {**page, "url": address, "note": f"{address} refused the request ({refusal}), so this is the Internet Archive's copy from {saved}. The page may have changed since."}


# MARK: Papers


def paper(address, refusal):
    """The full text of a paper from a free copy, or its record and abstract. None if the address isn't a paper."""
    deadline = time.monotonic() + PAPER_SECONDS
    doi = doi_of(address)
    if not doi:
        return None
    blocked = host(address)
    why = f"{address} refused the request ({refusal})"
    try:
        epmc = europe_pmc(doi, deadline)
    except fetch.Unreadable:
        epmc = None
    if epmc and epmc.get("text"):
        return {**epmc, "url": address, "note": f"{why}, so this is the full text from Europe PMC"}
    try:
        work = openalex(doi, deadline)
    except fetch.Unreadable:
        work = None
    if work:
        tried = 0
        for copy in free_copies(work):
            left = deadline - time.monotonic()
            if tried == COPIES or left < 5:
                break
            if host(copy) in (blocked, "doi.org"):
                continue
            tried += 1
            try:
                page = fetch.fetch(copy, timeout=min(COPY_SECONDS, left))
            except fetch.Unreadable:
                continue
            if len(page["text"]) >= FULL_TEXT:
                return {**page, "note": f"{why}, so this is a free copy from {page['url']}, listed by OpenAlex. It may be a preprint or another version."}
        return {"url": address, "title": work.get("title") or "", "text": record(work, epmc), "record": True,
                "note": f"{why}, so this is the paper's record from OpenAlex"}
    if epmc:
        return {"url": address, "title": epmc.get("title") or "", "text": epmc_record(epmc), "record": True,
                "note": f"{why}, so this is the paper's record from Europe PMC"}
    return None


def doi_of(address):
    """The DOI of the paper at `address`, from the address itself or, for ScienceDirect and ResearchGate, from Crossref."""
    site, path = host(address), urlsplit(address).path
    if site == "doi.org" or site == "dx.doi.org":
        return clean_doi(path.lstrip("/"))
    if site.endswith("ssrn.com") and (match := re.search(r"abstract_?id=(\d+)", address, re.I)):
        return f"10.2139/ssrn.{match[1]}"
    if site == "nature.com" and (match := re.match(r"/articles/([\w.-]+)", path)):
        return f"10.1038/{match[1]}"
    if site.endswith("sciencedirect.com") and (match := re.search(r"/pii/(S?[\dX]+)", path, re.I)):
        return crossref_doi(f"filter=alternative-id:{match[1]}")
    if site == "researchgate.net" and (match := re.match(r"/publication/\d+_(.+)", path)):
        title = match[1].replace("_", " ")
        return crossref_doi(f"query.title={quote(title)}", title)
    if match := DOI.search(address.split("://", 1)[-1].split("?", 1)[0]):
        return clean_doi(match[1])
    return None


def clean_doi(doi):
    doi = DOI_SUFFIX.sub("", re.sub(r"%2F", "/", doi, flags=re.I))
    return doi if DOI.fullmatch(doi) else None


def crossref_doi(query, title=None):
    try:
        items = get_json(f"https://api.crossref.org/works?{query}&rows=1&select=DOI,title")["message"]["items"]
    except (fetch.Unreadable, KeyError, TypeError):
        return None
    if not items:
        return None
    found = (items[0].get("title") or [""])[0]
    # A search by title finds something for any title, so only a close match counts.
    if title and difflib.SequenceMatcher(None, re.sub(r"\W+", " ", title.lower()), re.sub(r"\W+", " ", found.lower())).ratio() < 0.9:
        return None
    return items[0].get("DOI")


def openalex(doi, deadline=None):
    fields = "title,doi,publication_year,authorships,primary_location,locations,best_oa_location,abstract_inverted_index,cited_by_count,type"
    try:
        return get_json(f"https://api.openalex.org/works/doi:{quote(doi, safe='/')}?select={fields}", deadline)
    except fetch.Unreadable as error:
        if "HTTP 404" in str(error):
            return None
        raise


def free_copies(work):
    """Addresses of free copies, best first: the best copy, then the others, PDFs before landing pages."""
    locations = [work.get("best_oa_location") or {}] + list(work.get("locations") or [])
    seen = []
    for location in locations:
        if location and location.get("is_oa"):
            for address in (location.get("pdf_url"), location.get("landing_page_url")):
                if address and address not in seen:
                    seen.append(address)
    return seen


def abstract(index):
    """OpenAlex stores abstracts as {word: [positions]}."""
    if not isinstance(index, dict):
        return ""
    words = sorted((position, word) for word, positions in index.items() for position in positions)
    return " ".join(word for _, word in words)


def record(work, epmc=None):
    authors = [(item.get("author") or {}).get("display_name") for item in work.get("authorships") or []]
    authors = [name for name in authors if name]
    lines = []
    if authors:
        lines.append("Authors: " + ", ".join(authors[:MAX_AUTHORS]) + (f" and {len(authors) - MAX_AUTHORS} more" if len(authors) > MAX_AUTHORS else ""))
    venue = ((work.get("primary_location") or {}).get("source") or {}).get("display_name")
    published = " · ".join(part for part in (str(work.get("publication_year") or ""), venue) if part)
    if published:
        lines.append("Published: " + published)
    if work.get("doi"):
        lines.append("DOI: " + work["doi"])
    if work.get("cited_by_count") is not None:
        lines.append(f"Cited by: {work['cited_by_count']}")
    text = abstract(work.get("abstract_inverted_index")) or (epmc or {}).get("abstract") or ""
    parts = ["\n".join(lines)]
    if text:
        parts.append("## Abstract\n\n" + text)
    copies = free_copies(work)
    parts.append("## Free copies\n\n" + "\n".join(f"- {copy}" for copy in copies) if copies else "No free copy is listed.")
    return "\n\n".join(parts)


# MARK: Europe PMC


def europe_pmc(doi, deadline=None):
    """{"title", "abstract"} for a paper Europe PMC holds, with "text" when it has the full text. None if it doesn't hold it."""
    query = quote(f'DOI:"{doi}"')
    results = get_json(f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query={query}&resultType=core&format=json", deadline)
    found = ((results.get("resultList") or {}).get("result") or [])
    if not found:
        return None
    item = found[0]
    paper = {"title": html_text(item.get("title") or ""), "abstract": html_text(item.get("abstractText") or ""),
             "authors": item.get("authorString") or "", "year": item.get("pubYear") or "", "doi": doi}
    if item.get("inEPMC") == "Y" or item.get("inPMC") == "Y":
        identifier = item.get("pmcid") or item.get("id")
        try:
            title, text = jats(get(f"https://www.ebi.ac.uk/europepmc/webservices/rest/{identifier}/fullTextXML", FULL_TEXT_SECONDS, deadline))
        except (fetch.Unreadable, lxml.etree.LxmlError, ValueError):
            text = ""
        if text:
            paper.update(title=title or paper["title"], text=text)
    return paper


def epmc_record(paper):
    lines = [line for line in (paper.get("authors") and "Authors: " + paper["authors"], paper.get("year") and "Published: " + paper["year"], "DOI: https://doi.org/" + paper["doi"]) if line]
    return "\n".join(lines) + ("\n\n## Abstract\n\n" + paper["abstract"] if paper.get("abstract") else "")


def jats(xml):
    """The title and text of a JATS XML article, the format of PubMed Central and Europe PMC."""
    parser = lxml.etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, recover=True)
    root = lxml.etree.fromstring(xml, parser)
    if root is None:
        return "", ""
    for math in list(root.iter(MATHML)):
        tail = math.tail
        replacement = math.get("alttext") or ""
        parent = math.getparent()
        if parent is not None:
            previous = math.getprevious()
            text = replacement + (tail or "")
            if previous is not None:
                previous.tail = (previous.tail or "") + text
            else:
                parent.text = (parent.text or "") + text
            parent.remove(math)
    title = inline(root.find(".//article-meta//article-title"))
    out = []
    for summary in root.iterfind(".//article-meta/abstract"):
        out.append("## Abstract")
        block(summary, out, 2)
    body = root.find(".//body")
    if body is not None:
        block(body, out, 1)
    return title, "\n\n".join(part for part in out if part.strip())


def inline(node):
    return " ".join("".join(node.itertext()).split()) if node is not None else ""


def block(node, out, depth):
    for child in node:
        tag = child.tag if isinstance(child.tag, str) else ""
        if tag == "sec":
            heading = child.find("title")
            if heading is not None and inline(heading):
                out.append("#" * min(depth + 1, 6) + " " + inline(heading))
            block(child, out, depth + 1)
        elif tag == "p":
            out.append(inline(child))
        elif tag == "list":
            out.append("\n".join("- " + inline(item) for item in child.iterfind("list-item")))
        elif tag in ("fig", "table-wrap"):
            caption = inline(child.find("caption"))
            label = inline(child.find("label")) or ("Figure" if tag == "fig" else "Table")
            if caption:
                out.append(f"[{label}: {caption}]")
        elif tag == "disp-formula":
            tex = child.find(".//tex-math")
            out.append(inline(tex) or inline(child))
        elif tag in ("title", "label", "ref-list", "ack", "fn-group", "app-group", "glossary"):
            continue
        else:
            block(child, out, depth)
