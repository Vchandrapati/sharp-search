"""Word, PowerPoint and Excel files and EPUB books as Markdown. All four are zip files of XML.

The zip and its XML are untrusted: the unpacked size is limited, so a small zip can't unpack to
gigabytes, and the XML parser resolves no entities and loads nothing from the network.
"""

import io
import posixpath
import re
import zipfile

import lxml.etree

KINDS = ("docx", "pptx", "xlsx", "epub")
MAX_UNPACKED = 200 << 20
MAX_ROWS = 1000
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PARSER = lxml.etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, recover=True)


def open_zip(body):
    archive = zipfile.ZipFile(io.BytesIO(body))
    if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED:
        raise ValueError("unpacks to too much")
    return archive


def kind_of(body):
    """docx, pptx, xlsx or epub for a zip of that kind, else None."""
    try:
        names = set(open_zip(body).namelist())
    except (zipfile.BadZipFile, ValueError):
        return None
    for name, kind in (("word/document.xml", "docx"), ("ppt/presentation.xml", "pptx"), ("xl/workbook.xml", "xlsx"), ("META-INF/container.xml", "epub")):
        if name in names:
            return kind
    return None


def xml(archive, name):
    return lxml.etree.fromstring(archive.read(name), PARSER)


def text(body, kind, html_text):
    """{"title", "text"} of the file. html_text turns an EPUB chapter's XHTML into Markdown."""
    archive = open_zip(body)
    title = ""
    if "docProps/core.xml" in archive.namelist():
        found = xml(archive, "docProps/core.xml").find("{http://purl.org/dc/elements/1.1/}title")
        title = " ".join((found.text or "").split()) if found is not None else ""
    if kind == "epub":
        return epub(archive, html_text)
    parts = {"docx": docx, "pptx": pptx, "xlsx": xlsx}[kind](archive)
    return {"title": title, "text": "\n\n".join(part for part in parts if part.strip())}


def runs(node, tag):
    return "".join(piece.text or "" for piece in node.iter(tag)).strip()


def table(rows):
    rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    lines = ["| " + " | ".join(cell.replace("|", "\\|") for cell in row + [""] * (width - len(row))) + " |" for row in rows]
    return "\n".join(lines[:1] + ["|" + " --- |" * width] + lines[1:])


def docx(archive):
    for block in xml(archive, "word/document.xml").find(f"{W}body"):
        if block.tag == f"{W}tbl":
            yield table([[" ".join(runs(paragraph, f"{W}t") for paragraph in cell.iter(f"{W}p")).strip() for cell in row.iter(f"{W}tc")] for row in block.iter(f"{W}tr")])
        elif block.tag == f"{W}p":
            line = runs(block, f"{W}t")
            style = block.find(f"{W}pPr/{W}pStyle")
            style = style.get(f"{W}val", "") if style is not None else ""
            if match := re.fullmatch(r"(?i)heading\s*([1-6])|title", style):
                line = "#" * int(match[1] or 1) + " " + line if line else line
            elif block.find(f"{W}pPr/{W}numPr") is not None and line:
                line = "- " + line
            yield line


def pptx(archive):
    slides = sorted((name for name in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)), key=lambda name: int(re.sub(r"\D", "", name)))
    for number, name in enumerate(slides, 1):
        lines = [runs(paragraph, f"{A}t") for paragraph in xml(archive, name).iter(f"{A}p")]
        yield f"## Slide {number}\n\n" + "\n".join(line for line in lines if line)


def xlsx(archive):
    names = set(archive.namelist())
    shared = [runs(item, f"{S}t") for item in xml(archive, "xl/sharedStrings.xml").iter(f"{S}si")] if "xl/sharedStrings.xml" in names else []
    targets = {rel.get("Id"): rel.get("Target") for rel in xml(archive, "xl/_rels/workbook.xml.rels")} if "xl/_rels/workbook.xml.rels" in names else {}
    for sheet in xml(archive, "xl/workbook.xml").iter(f"{S}sheet"):
        target = targets.get(sheet.get(f"{R}id"), "")
        path = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("xl", target))
        if path not in names:
            continue
        rows = []
        for row in xml(archive, path).iter(f"{S}row"):
            cells = []
            for cell in row.iter(f"{S}c"):
                column = column_of(cell.get("r") or "") if cell.get("r") else len(cells)
                cells += [""] * (column - len(cells))
                value = cell.findtext(f"{S}v") or ""
                if cell.get("t") == "s" and value.isdigit() and int(value) < len(shared):
                    value = shared[int(value)]
                elif cell.get("t") == "inlineStr":
                    value = runs(cell, f"{S}t")
                cells.append(" ".join(value.split()))
            rows.append(cells)
        extra = len(rows) - MAX_ROWS
        yield f"## {sheet.get('name')}\n\n" + table(rows[:MAX_ROWS]) + (f"\n\n[{extra} more rows left out]" if extra > 0 else "")


def column_of(reference):
    """0 for column A of a cell reference such as A1, 27 for AB7."""
    number = 0
    for letter in re.match(r"[A-Z]*", reference.upper())[0]:
        number = number * 26 + ord(letter) - 64
    return max(number - 1, 0)


def epub(archive, html_text):
    rootfile = xml(archive, "META-INF/container.xml").find(".//{*}rootfile").get("full-path")
    package = xml(archive, rootfile)
    folder = posixpath.dirname(rootfile)
    manifest = {item.get("id"): item.get("href") for item in package.iter("{*}item")}
    title = package.findtext(".//{http://purl.org/dc/elements/1.1/}title") or ""
    chapters = []
    for reference in package.iter("{*}itemref"):
        href = manifest.get(reference.get("idref"))
        name = posixpath.normpath(posixpath.join(folder, href)) if href else None
        if name in archive.namelist():
            chapters.append(html_text(archive.read(name)))
    return {"title": " ".join(title.split()), "text": "\n\n".join(chapter for chapter in chapters if chapter.strip())}
