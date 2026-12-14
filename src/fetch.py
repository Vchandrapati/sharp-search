"""Fetch a web page and convert it to Markdown: {"url", "title", "text"}.

Only public IPs are reached: the host and every redirect target are resolved and checked, and curl
is pinned to the checked IP. A page with scripts but no text is treated as a JavaScript bot check:
challenge.mjs runs its scripts offline, and the fetch follows the navigation they trigger.
Usage: fetch.py <url>
"""

import codecs
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urldefrag, urljoin, urlsplit

import lxml.etree
import lxml.html
from curl_cffi import CurlOpt, requests
from curl_cffi._wrapper import ffi, lib

import apispec
import office

MAX_BYTES = 2 << 20
MAX_REDIRECTS = 5
# Seconds for a whole fetch, not for each request.
TIMEOUT = 30
MAX_ADDRESS = 500
CHALLENGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "challenge")
ROUNDS = 2
# A page with scripts, less text and fewer links than this may be a bot check that answers like a
# page. Short pages and JavaScript apps look the same.
SPARSE = 1000
SPARSE_LINKS = 10
CHALLENGE_SECONDS = 10
# RLIMIT_DATA for challenge.mjs. It reserves about 370 MB at start, so this leaves it about 400 MB.
CHALLENGE_KB = 768 << 10
NAT64 = ipaddress.ip_network("64:ff9b::/96")
# A site's other IPs are tried when the first doesn't answer within CONNECT_MS.
MAX_IPS = 3
CONNECT_MS = 5000
# Requests to one site are at least GAP seconds apart, and a site that answers 429 is left alone for its
# Retry-After (BACKOFF without one, at most MAX_BACKOFF). This keeps your IP in good standing.
GAP = 0.5
BACKOFF = 10
MAX_BACKOFF = 60
NO_CONNECTION = re.compile(r"curl: \((7|28)\)|Failed to connect|Connection refused|Connection timed out|Could not connect", re.I)
# PDFs are read by pdftext.py, and Word, PowerPoint, Excel and EPUB files by office.py, with a larger
# download limit than pages: papers and documents often run to several MB.
PDF_READER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pdftext.py")
FILE_KINDS = {
    "application/pdf", "application/x-pdf", "application/epub+zip",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
GENERIC_KINDS = {"application/octet-stream", "binary/octet-stream", "application/download", "application/force-download", "application/zip"}
MAX_FILE_BYTES = 20 << 20
PDF_SECONDS = 30
# RLIMIT_DATA for pdftext.py.
PDF_KB = 1 << 20

DROPPED = {
    "script", "style", "noscript", "svg", "canvas", "iframe", "object", "head", "nav", "footer", "aside", "button", "select", "textarea",
}
DROPPED_ROLES = {"navigation", "banner", "contentinfo", "complementary", "search", "dialog"}
# An inline style that hides an element. Readers never see its text, so it can only mislead the agent.
HIDDEN_STYLE = re.compile(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse))\s*(?:!important\s*)?(?:;|$)", re.I)
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
BLOCKS = {
    "address", "article", "blockquote", "details", "div", "dl", "dd", "dt", "fieldset", "figcaption", "figure", "form", "header", "hr",
    "main", "ol", "p", "section", "summary", "table", "td", "th", "ul",
}
# The most text in a table cell for its row to be one line. A table that lays out a page has cells with more.
CELL = 1000
# Stands for one level of list indentation until text_of has stripped each line.
INDENT = "\x00"
MAX_ALT = 200

# React's streaming SSR moves late content into place with $RC(boundary, content) and
# $RS(segment, placeholder).
STREAMED = re.compile(r'\$(RC|RS)\("([^"]+)","([^"]+)"\)')


class Unreadable(Exception):
    """An error message for the agent, when a page can't be read."""


def inline(text):
    return re.sub(r"\s+", " ", text or "")


def shown(node):
    """Whether a reader sees the node: an element that isn't hidden or dropped."""
    return (isinstance(node.tag, str) and node.tag not in DROPPED and node.get("role") not in DROPPED_ROLES
            and node.get("hidden") is None and node.get("aria-hidden") != "true" and not HIDDEN_STYLE.search(node.get("style") or ""))


class Out(list):
    """The rendered pieces of a page, and the tables whose header row has been written."""

    def __init__(self, tables=None):
        super().__init__()
        self.tables = set() if tables is None else tables


def render(node, base, out):
    if not shown(node):
        return
    tag = node.tag
    # Streamed pages put content in <template>, but one with only text holds data, like a site's settings as JSON.
    if tag == "template" and not len(node):
        return
    if tag == "pre":
        out.append("\n\n```\n" + node.text_content().strip("\n") + "\n```\n\n")
        return
    if tag == "code":
        code = inline(node.text_content()).strip()
        if code:
            fence = "``" if "`" in code else "`"
            out.append(f"{fence}{code}{fence}")
        return
    if tag == "math" and (tex := math_tex(node)):
        out.append(f"\n\n$${tex}$$\n\n" if node.get("display") == "block" else f"${tex}$")
        return
    if tag == "img":
        alt = inline(node.get("alt")).strip()
        if alt and len(alt) <= MAX_ALT:
            out.append(alt if any(True for _ in node.iterancestors("a")) else f"[Image: {alt}]")
        return
    # Cloudflare hides email addresses from scrapers, but readers see them.
    if node.get("data-cfemail"):
        out.append(cf_email(node.get("data-cfemail")) or "")
        return
    if tag == "tr" and (row := cells(node, base)) is not None:
        if any(row):
            out.append("\n| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |")
            table = next(node.iterancestors("table"), None)
            if table is not None and table not in out.tables:
                out.tables.add(table)
                out.append("\n|" + " --- |" * len(row))
        return
    if tag == "li":
        render_item(node, base, out)
        return
    if tag == "shreddit-comment":
        render_comment(node, base, out)
        return
    nested_list = tag in ("ul", "ol") and any(True for _ in node.iterancestors("li"))
    if tag == "br":
        out.append("\n")
    elif tag in BLOCKS and not nested_list:
        out.append("\n\n")
    elif tag in HEADINGS:
        out.append("\n\n" + "#" * int(tag[1]) + " ")

    start = len(out)
    out.append(inline(node.text))
    for child in node:
        render(child, base, out)
        out.append(inline(child.tail))
    if tag == "a":
        href = resolve(base, node.get("href") or "")
        label = "".join(out[start:]).strip()
        if href and "/cdn-cgi/l/email-protection" in href:
            out[start:] = [cf_email(urldefrag(href)[1]) or label]
        elif label and href and href.startswith(("http://", "https://")) and urldefrag(href)[0] != urldefrag(base)[0] and len(href) <= MAX_ADDRESS:
            out[start:] = [f"[{label}]({href})"]

    if (tag in BLOCKS and not nested_list) or tag in HEADINGS:
        out.append("\n\n")


def render_item(node, base, out):
    """A list item on one line with its marker, numbered in an ordered list and indented when nested. An empty item is left out."""
    inner = Out(out.tables)
    inner.append(inline(node.text))
    for child in node:
        render(child, base, inner)
        inner.append(inline(child.tail))
    content = "".join(inner).strip(" \t\r\n" + INDENT)
    # Some pages write their own bullet into each item.
    content = re.sub(r"^[•◦▪▫‣∙·–—]\s*", "", content)
    if not content:
        return
    parent = node.getparent()
    marker = "-"
    if parent is not None and parent.tag == "ol":
        try:
            first = int(parent.get("start") or 1)
        except ValueError:
            first = 1
        marker = f"{first + sum(1 for sibling in node.itersiblings('li', preceding=True) if shown(sibling))}."
    depth = max(0, sum(1 for _ in node.iterancestors("ul", "ol")) - 1)
    out.append("\n" + INDENT * depth + marker + " " + content)


def render_comment(node, base, out):
    """A Reddit comment as a list item: author, score and text, with its replies nested under it."""
    depth = sum(1 for _ in node.iterancestors("shreddit-comment"))
    replies = [child for child in node.iterdescendants("shreddit-comment") if next(child.iterancestors("shreddit-comment")) is node]
    own = [element for element in node.iterdescendants() if isinstance(element.tag, str) and next(element.iterancestors("shreddit-comment")) is node]
    body = [element for element in own if (element.get("id") or "").endswith("-comment-rtjson-content")] or [
        element for element in own if element.get("slot") == "comment"]
    inner = Out(out.tables)
    for child in body:
        render(child, base, inner)
    text = "".join(inner).strip(" \t\r\n" + INDENT)
    author = node.get("author") or "unknown"
    score = f" ({node.get('score')} points)" if node.get("score") not in (None, "") else ""
    # Lines after the first stay under the comment's marker.
    lines = re.sub(r"\n\s*\n+", "\n\n", text).split("\n")
    text = "\n".join(lines[:1] + [INDENT * (depth + 1) + line if line.strip() else "" for line in lines[1:]])
    out.append("\n" + INDENT * depth + f"- u/{author}{score}: " + (text or "[no text]"))
    for reply in replies:
        render(reply, base, out)


def math_tex(node):
    """The LaTeX of a MathML formula, from its alttext or its TeX annotation."""
    tex = node.get("alttext")
    if not tex:
        annotation = next((item for item in node.iter("annotation") if "tex" in (item.get("encoding") or "")), None)
        tex = annotation.text if annotation is not None else ""
    return inline(tex).strip()


def cf_email(encoded):
    """Decodes an address hidden by Cloudflare: hex bytes, each XORed with the first."""
    try:
        data = bytes.fromhex(encoded or "")
        address = bytes(byte ^ data[0] for byte in data[1:]).decode()
    except (ValueError, IndexError, UnicodeDecodeError):
        return None
    return address if re.fullmatch(r"[^@\s]+@[^@\s]+", address) else None


def cells(row, base):
    """The cells of a table row, when the row is one line: all it shows is its own cells, each short and with no code, table
    or row inside. None for any other row, such as one that lays out a page: its cells are blocks."""
    found = [child for child in row if shown(child)]
    if not found or (row.text or "").strip() or any((child.tail or "").strip() for child in row):
        return None
    if any(cell.tag not in ("td", "th") or list(cell.iter("tr", "pre", "table")) or len(inline(cell.text_content())) > CELL for cell in found):
        return None
    return [inline(text_of([cell], base)) for cell in found]


def resolve(base, address):
    """The absolute URL that `address` leads to from `base`, or None if it isn't a valid URL."""
    try:
        return urljoin(base, address)
    except ValueError:
        return None


def move_into_place(source, anchor):
    if source.text:
        previous = anchor.getprevious()
        if previous is not None:
            previous.tail = (previous.tail or "") + source.text
        else:
            anchor.getparent().text = (anchor.getparent().text or "") + source.text
    for child in list(source):
        anchor.addprevious(child)
    source.drop_tree()


def place_streamed(roots):
    nodes = [node for root in roots for node in root.iter()]
    found = {node.get("id"): node for node in nodes if isinstance(node.tag, str) and node.get("id")}
    for script in [node for node in nodes if node.tag == "script"]:
        for call, first, second in STREAMED.findall(script.text or ""):
            moved, there = (found.get(first), found.get(second)) if call == "RS" else (found.get(second), found.get(first))
            if moved is None or there is None or moved.getparent() is None or there.getparent() is None:
                continue
            if call == "RS":
                move_into_place(moved, there)
                there.drop_tree()
                continue
            # The loading fallback runs up to the matching <!--/$--> comment.
            loading, depth, end = [there], 0, None
            for node in there.itersiblings():
                if node.tag is lxml.etree.Comment:
                    if node.text == "/$" and depth == 0:
                        end = node
                        break
                    depth += {"$": 1, "$?": 1, "$!": 1, "/$": -1}.get(node.text, 0)
                loading.append(node)
            if end is not None:
                for node in loading:
                    node.getparent().remove(node)
                move_into_place(moved, end)


def text_of(nodes, base):
    out = Out()
    for node in nodes:
        render(node, base, out)
    lines, code = [], False
    for line in "".join(out).split("\n"):
        if line.strip() == "```":
            line, code = "```", not code
        lines.append(line.rstrip() if code else line.strip().replace(INDENT, "  "))
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    # Sites often repeat a block for another screen size, such as sign-in links for mobile and desktop.
    blocks = []
    for block in text.split("\n\n"):
        if not blocks or block != blocks[-1] or block.startswith("```"):
            blocks.append(block)
    return "\n\n".join(blocks)


def page_text(body, base, charset):
    # lxml doesn't know every charset name that Python does.
    if charset:
        body = body.decode(charset, errors="replace").encode()
    document = lxml.html.fromstring(body, parser=lxml.html.HTMLParser(encoding="utf-8") if charset else None)
    title = document.findtext(".//title") or ""
    # lxml parses content after </html> as extra root elements.
    roots = [document, *document.itersiblings()]
    place_streamed(roots)
    text = text_of(roots, base)
    mains = document.xpath("//main") or document.xpath("//article")
    if len(mains) == 1:
        main = text_of(mains, base)
        if len(main) * 2 > len(text):
            # Pages often put their main heading just before <main>.
            heading = next((node for node in document.iter("h1") if shown(node) and mains[0] not in node.iterancestors()), None)
            heading = inline(heading.text_content()).strip() if heading is not None else ""
            text = f"# {heading}\n\n{main}" if heading and heading not in main else main
    return inline(title).strip(), text


def links(body):
    """How many links lead to other pages, menus included. A bot check has next to none."""
    document = lxml.html.fromstring(body)
    addresses = [(a.get("href") or "").strip().lower() for root in (document, *document.itersiblings()) for a in root.iter("a")]
    return sum(bool(address) and not address.startswith(("#", "javascript:", "mailto:", "tel:")) for address in addresses)


def charset_of(response, body):
    """None leaves the detection to lxml, which assumes Latin-1 when the page doesn't declare one."""
    named = response.charset_encoding
    if named:
        try:
            return codecs.lookup(named).name
        except LookupError:
            pass
    try:
        # Truncating at MAX_BYTES may have split the last character.
        codecs.getincrementaldecoder("utf-8")().decode(body, final=False)
        return "utf-8"
    except UnicodeDecodeError:
        return None


def public(ip):
    ip = ipaddress.ip_address(ip.split("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip in NAT64:
        ip = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
    return ip.is_global and not ip.is_multicast


def addresses(address):
    """The port, and the IPs to connect to: the preferred one, then other public ones in case it doesn't answer.
    Raises Unreadable when the preferred IP isn't public."""
    try:
        parts = urlsplit(address)
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        parts, port = None, None
    if port is None or parts.scheme not in ("http", "https") or not parts.hostname:
        raise Unreadable(f"not an http(s) URL: {address}")
    try:
        found = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise Unreadable(f"could not resolve {parts.hostname}")
    # Containers often have no IPv6 route, so IPv4 comes first.
    ips = sorted(dict.fromkeys(info[4][0] for info in found), key=lambda ip: ":" in ip)
    if not ips or not public(ips[0]):
        raise Unreadable(f"{parts.hostname} is not a public address")
    return port, [ips[0]] + [ip for ip in ips[1:] if public(ip)][:MAX_IPS - 1]


def pin(session, ip, port):
    """Pin the session's next request to a checked IP, so that curl never does its own DNS lookup."""
    # curl_cffi doesn't build the curl_slist that CONNECT_TO takes.
    pinned = lib.curl_slist_append(ffi.NULL, f"::{f'[{ip}]' if ':' in ip else ip}:{port}".encode())
    session.curl_options = {CurlOpt.CONNECT_TO: ffi.gc(pinned, lib.curl_slist_free_all)}


next_turn = {}
turns_lock = threading.Lock()


def wait_turn(site, deadline):
    """Waits until the site may get another request. Raises Unreadable when that's past the deadline."""
    with turns_lock:
        now = time.monotonic()
        if len(next_turn) > 1000:
            for name in [name for name, at in next_turn.items() if at < now]:
                del next_turn[name]
        start = max(now, next_turn.get(site, 0))
        if start > now and start > deadline - 1:
            raise Unreadable(f"could not load the page: {site} asked for fewer requests, try again in {int(start - now) + 1} s")
        next_turn[site] = start + GAP
    if start > now:
        time.sleep(start - now)


def back_off(site, response):
    try:
        seconds = float(response.headers.get("retry-after") or BACKOFF)
    except ValueError:
        seconds = BACKOFF
    with turns_lock:
        next_turn[site] = max(next_turn.get(site, 0), time.monotonic() + min(max(seconds, 0), MAX_BACKOFF))


def load(session, deadline, method, address, data=None, headers=None, limit=None):
    """Redirects are followed here, not by curl, so that each target is checked. `limit` overrides MAX_BYTES for a text body."""
    for _ in range(MAX_REDIRECTS + 1):
        port, ips = addresses(address)
        site = urlsplit(address).hostname
        wait_turn(site, deadline)
        for attempt, ip in enumerate(ips):
            pin(session, ip, port)
            # The timeout argument only limits connecting and stalling, so a slow steady response
            # would never time out. 0 would mean no limit.
            session.curl_options[CurlOpt.TIMEOUT_MS] = max(1, int((deadline - time.monotonic()) * 1000))
            if len(ips) > 1:
                session.curl_options[CurlOpt.CONNECTTIMEOUT_MS] = CONNECT_MS
            try:
                response = session.request(method, address, data=data, headers=headers, timeout=20, allow_redirects=False, stream=True)
                break
            except Exception as error:
                # An IP that doesn't answer: another of the site's IPs may.
                if attempt + 1 < len(ips) and NO_CONNECTION.search(str(error)) and deadline - time.monotonic() > 1:
                    continue
                raise Unreadable(f"could not load the page: {str(error).split('. See ')[0]}")
        location = response.headers.get("location")
        if response.status_code not in (301, 302, 303, 307, 308) or not location:
            break
        response.close()
        # pin rejects a target that isn't a valid URL.
        address = resolve(address, location) or location
        if response.status_code == 303 or (method == "POST" and response.status_code in (301, 302)):
            method, data, headers = "GET", None, None
    else:
        raise Unreadable("could not load the page: too many redirects")
    if response.status_code == 429:
        back_off(site, response)
    try:
        check_blocked(response.status_code)
        if response.status_code >= 400:
            raise Unreadable(f"could not load the page: HTTP {response.status_code}")
        kind = response.headers.get("content-type", "text/html").split(";")[0].strip().lower()
        # Some servers send files as a generic download; the body's first bytes tell.
        maybe_file = kind in FILE_KINDS or kind in GENERIC_KINDS
        if not (maybe_file or kind.startswith("text/") or kind.endswith(("json", "xml", "javascript", "yaml"))):
            raise Unreadable(f"not a text page: {kind}")
        limit = MAX_FILE_BYTES if maybe_file else (limit or MAX_BYTES)
        body = bytearray()
        truncated = False
        for chunk in response.iter_content():
            room = limit - len(body)
            body.extend(chunk[:room])
            if len(chunk) > room:
                truncated = True
                break
        body = bytes(body)
        if maybe_file:
            file_kind = "application/pdf" if b"%PDF-" in body[:1024] else office.kind_of(body) if body[:4] == b"PK\x03\x04" and not truncated else None
            if truncated and (file_kind or body[:4] == b"PK\x03\x04"):
                raise Unreadable(f"the file is larger than {MAX_FILE_BYTES >> 20} MB")
            if not file_kind:
                raise Unreadable(f"not a text page: {kind}")
            kind = file_kind
        check_blocked(response.status_code, body)
    except Unreadable:
        raise
    except Exception as error:
        raise Unreadable(f"could not load the page: {str(error).split('. See ')[0]}")
    finally:
        response.close()
    return address, kind, charset_of(response, body), body, truncated


def pdf_text(body):
    """The title and text of a PDF, read by pdftext.py in its own process with a time and memory limit."""
    command = ["/bin/sh", "-c", f'ulimit -d {PDF_KB} && exec "$0" -I "$1"', sys.executable, PDF_READER]
    try:
        answer = subprocess.run(command, input=body, capture_output=True, timeout=PDF_SECONDS, check=True)
        result = json.loads(answer.stdout)
    except subprocess.TimeoutExpired:
        raise Unreadable("the PDF took too long to read")
    except Exception:
        raise Unreadable("the PDF could not be read")
    if not isinstance(result, dict) or result.get("error"):
        raise Unreadable(str(result.get("error")) if isinstance(result, dict) else "the PDF could not be read")
    if not result.get("text"):
        raise Unreadable("the PDF has no text to extract: it may be scanned images")
    return {"title": result.get("title") or "", "text": result["text"]}


def run_scripts(address, html):
    """Return the navigation that the page's scripts trigger, {} if none, or None if the run fails."""
    # The shell becomes challenge.mjs, so that the timeout kills the right process.
    command = ["/bin/sh", "-c", f'ulimit -d {CHALLENGE_KB} && exec "$0"', CHALLENGE]
    try:
        answer = subprocess.run(command, input=json.dumps({"url": address, "html": html}).encode(), capture_output=True, timeout=CHALLENGE_SECONDS, check=True)
        step = json.loads(answer.stdout)
    except Exception:
        return None
    return step if isinstance(step, dict) else None


def challenge(session, address, html):
    step = run_scripts(address, html)
    if not step or not isinstance(step.get("url"), str) or not isinstance(step.get("method"), str) or not (url := resolve(address, step["url"])):
        return None
    site = urlsplit(address)
    target = urlsplit(url)
    if target.scheme not in ("http", "https") or target.netloc != site.netloc:
        return None
    for pair in (step.get("cookie") or "").split(";"):
        name, _, value = pair.strip().partition("=")
        if name:
            session.cookies.set(name, value, domain=site.hostname)
    return step["method"], url, step.get("body"), {"content-type": step["type"]} if step.get("type") else None


def fetch_in(session, address, deadline):
    """Returns the page, and whether it may be a bot check that answers like a page."""
    request = ("GET", address)
    shown = None
    for sent_on in range(ROUNDS + 1):
        url, kind, charset, body, truncated = load(session, deadline, *request)
        page = {"url": shown or url, "title": ""}
        if kind == "application/pdf":
            page.update(pdf_text(body))
            return page, False
        if kind in office.KINDS:
            try:
                page.update(office.text(body, kind, lambda html: page_text(html, url, None)[1]))
            except Exception:
                raise Unreadable(f"the {kind} file could not be read")
            if not page["text"].strip():
                raise Unreadable(f"the {kind} file has no text")
            return page, False
        # The page goes on past MAX_BYTES, so the agent is told that the end is missing.
        if truncated:
            page["truncated"] = True
        if kind not in ("text/html", "application/xhtml+xml") or not body.strip():
            page["text"] = body.decode(charset or "utf-8", errors="replace")
            return page, False
        try:
            title, text = page_text(body, url, charset)
        except lxml.etree.ParserError:
            # A cut-off page may end before its first element.
            if not truncated:
                raise
            title, text = "", ""
        scripted = b"<script" in body.lower()
        # A cut-off page is a real page: a bot check is far smaller than MAX_BYTES. API docs that load a
        # spec aren't bot checks either.
        if text or truncated or sent_on == ROUNDS or not scripted or docs_link(body, charset, url):
            break
        request = challenge(session, url, body.decode(charset or "utf-8", errors="replace"))
        if request is None:
            break
        # Report the requested URL, not the bot check's.
        shown = shown or url
    sparse = not truncated and scripted and len(text) < SPARSE and links(body) < SPARSE_LINKS
    page.update(title=title, text=text)
    # API docs that load their content from a spec show next to no text. sources.py reads the spec.
    if len(text) < 2 * SPARSE and (link := docs_link(body, charset, url)):
        page.update([link])
        sparse = False
    return page, sparse


def docs_link(body, charset, url):
    """("spec", address) for API docs that load a spec, ("spec_script", address) for Swagger UI that names its
    spec in a settings script, or None."""
    html = body.decode(charset or "utf-8", errors="replace")
    if spec := apispec.find(html, url):
        return "spec", spec
    if script := apispec.initializer(html, url):
        return "spec_script", script
    return None


# MARK: Fallbacks
#
# Workarounds for sites that block a fetch, found by trial against tests/bots.py. With FALLBACKS
# off (server.py --no-fallbacks) none of this applies.

FALLBACKS = True
# 202 and 405 are AWS WAF's challenge and CAPTCHA.
REFUSALS = {202, 401, 403, 405, 429}
# Anubis and Akamai, which answer 200.
BOT_CHECKS = (b'id="anubis_version"', b'id="sec-if-cpt-container"')
# The link previews of Slack and iMessage.
AGENTS = (
    "Slackbot-LinkExpanding 1.0 (+https://api.slack.com/robots)",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_11_1) AppleWebKit/601.2.4 (KHTML, like Gecko) Version/9.0.1 Safari/601.2.4 facebookexternalhit/1.1 Facebot Twitterbot/1.0",
)


class Blocked(Unreadable):
    """The site answered with a bot check. Another user agent may get through."""


def check_blocked(status, body=b""):
    if FALLBACKS and status in REFUSALS:
        raise Blocked(f"could not load the page: HTTP {status}")
    if FALLBACKS and any(mark in body for mark in BOT_CHECKS):
        raise Blocked("could not load the page: blocked by a bot check")


def fetch(address, timeout=None):
    """Fetch `address` as {"url", "title", "text"}, within `timeout` seconds (default TIMEOUT). Raises Unreadable on failure."""
    deadline = time.monotonic() + (timeout or TIMEOUT)
    page = refusal = None
    try:
        with requests.Session(impersonate="safari") as session:
            page, sparse = fetch_in(session, address, deadline)
        if not (FALLBACKS and sparse):
            return page
    except Blocked as error:
        refusal = error
    for agent in AGENTS:
        try:
            with requests.Session(headers={"user-agent": agent}) as session:
                other, _ = fetch_in(session, address, deadline)
        except Unreadable:
            continue
        # Some sites answer the agents they don't serve with an empty page.
        if len(other["text"]) > (len(page["text"]) if page else 0):
            return other
    if page:
        return page
    raise refusal


if __name__ == "__main__":
    try:
        json.dump(fetch(sys.argv[1]), sys.stdout, ensure_ascii=False, indent=1)
    except Unreadable as error:
        sys.exit(str(error))
