"""Extract the text of a PDF. Reads the PDF on stdin and prints {"title", "text"} as JSON.

PDFs from the web are untrusted, so fetch.py runs this in its own process with a time and memory
limit: a malformed or hostile file can only take this process down.
Usage: pdftext.py < file.pdf
"""

import io
import json
import os
import re
import sys

# pypdf is copied into the image here, outside the SearXNG environment.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "deps"))

import pypdf  # noqa: E402

# Pages past this are left out, and the text says so.
MAX_PAGES = 500


def tidy(text):
    """Joins words split across lines by a hyphen, and drops trailing spaces and runs of blank lines."""
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
    text = "\n".join(line.rstrip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def extract(data):
    reader = pypdf.PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        # Many PDFs are encrypted with an empty password, only to restrict printing or copying.
        if not reader.decrypt(""):
            raise ValueError("the PDF is password protected")
    title = ""
    try:
        title = " ".join(str((reader.metadata or {}).get("/Title") or "").split())
    except Exception:
        pass
    parts = []
    pages = reader.pages
    for number, page in enumerate(pages[:MAX_PAGES], 1):
        try:
            text = tidy(page.extract_text() or "")
        except Exception:
            text = ""
        if text:
            parts.append(f"[Page {number}]\n\n{text}")
    if len(pages) > MAX_PAGES:
        parts.append(f"[Pages {MAX_PAGES + 1}-{len(pages)} left out]")
    return {"title": title, "text": "\n\n".join(parts), "pages": len(pages)}


if __name__ == "__main__":
    try:
        result = extract(sys.stdin.buffer.read())
    except Exception as error:
        message = str(error) if isinstance(error, ValueError) and "password" in str(error) else "the PDF could not be read"
        json.dump({"error": message}, sys.stdout)
    else:
        json.dump(result, sys.stdout, ensure_ascii=False)
