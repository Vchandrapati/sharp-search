"""OpenAPI and Swagger specs as Markdown: an index of endpoints, or one endpoint's details.

API docs built by Redoc, Swagger UI and the like are empty pages that load a spec with JavaScript.
fetch.py finds the spec's address in the page (find), and sources.py fetches it and shows its index.
A spec is often several MB, so the index lists each endpoint on one line, and a fetch of the page
with "#METHOD /path" appended shows that endpoint's parameters, request body and responses.
"""

import json
import re
from urllib.parse import urljoin, urlsplit

import yaml

METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
# Where API doc viewers take their spec's address from.
SPEC_ADDRESSES = [
    re.compile(r"<(?:redoc|rapi-doc|openapi-explorer)\b[^>]*?\bspec-url\s*=\s*[\"']([^\"']+)", re.I),
    re.compile(r"<elements-api\b[^>]*?\bapiDescriptionUrl\s*=\s*[\"']([^\"']+)", re.I),
    re.compile(r"\bRedoc\.init\(\s*[\"']([^\"']+)"),
    re.compile(r"\bSwaggerUIBundle\(\s*\{[^}]*?\burls?\s*:\s*\[?\s*\{?[^}\]]*?\burl\s*:\s*[\"']([^\"']+)", re.S),
    re.compile(r"\bSwaggerUIBundle\(\s*\{[^}]*?\burl\s*:\s*[\"']([^\"']+)", re.S),
    re.compile(r"<script\b[^>]*\bid\s*=\s*[\"']api-reference[\"'][^>]*\bdata-url\s*=\s*[\"']([^\"']+)", re.I),
]
# Swagger UI often keeps its settings in a script of their own.
INITIALIZER = re.compile(r"<script\b[^>]*\bsrc\s*=\s*[\"']([^\"']*swagger-initializer\.js[^\"']*)", re.I)
# Addresses in a script that look like a spec's.
SPEC_LIKE = re.compile(r"(?:https?://|\.?/)[^\s\"'`,<>=;()]*(?:openapi|swagger|api-docs)[^\s\"'`,<>=;()]*", re.I)
MAX_DESCRIPTION = 600
MAX_LINES = 400
DEPTH = 4


def find(html, base):
    """The address of the spec that the page's API doc viewer loads, or None."""
    for pattern in SPEC_ADDRESSES:
        if match := pattern.search(html):
            try:
                return urljoin(base, match[1].strip())
            except ValueError:
                return None
    return None


def initializer(html, base):
    """The address of the Swagger UI settings script that the page loads, or None."""
    if match := INITIALIZER.search(html):
        try:
            return urljoin(base, match[1].strip())
        except ValueError:
            return None
    return None


def find_in_script(script, base):
    """The spec address in a Swagger UI settings script. When the script works it out at run time, the
    likeliest of the spec-like addresses in it: one on the page's own site, else the first."""
    if found := find(script, base):
        return found
    try:
        candidates = [urljoin(base, address) for address in SPEC_LIKE.findall(script)]
    except ValueError:
        return None
    site = urlsplit(base).hostname
    return next((address for address in candidates if urlsplit(address).hostname == site), candidates[0] if candidates else None)


def parse(text):
    """The spec in `text` (JSON or YAML), or None if it isn't an OpenAPI or Swagger spec."""
    text = text.strip()
    if not text:
        return None
    try:
        spec = json.loads(text) if text[0] in "{[" else yaml.safe_load(text)
    except (ValueError, yaml.YAMLError, RecursionError):
        return None
    if isinstance(spec, dict) and ("openapi" in spec or "swagger" in spec) and isinstance(spec.get("paths"), dict):
        return spec
    return None


def clip(text, limit=MAX_DESCRIPTION):
    text = re.sub(r"<[^>]+>", " ", str(text or ""))
    text = re.sub(r" ([.,;:!?)])", r"\1", " ".join(text.split()))
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def operations(spec):
    for path, item in spec["paths"].items():
        if isinstance(item, dict):
            for method in METHODS:
                if isinstance(item.get(method), dict):
                    yield method.upper(), path, item[method], item


def index(spec, page):
    """Every endpoint on one line, grouped by tag."""
    info = spec.get("info") or {}
    lines = [f"API: {clip(info.get('title') or 'untitled', 200)}" + (f" (version {info['version']})" if info.get("version") else "")]
    servers = [server.get("url") for server in spec.get("servers") or [] if isinstance(server, dict) and server.get("url")]
    if not servers and spec.get("host"):
        servers = [f"{(spec.get('schemes') or ['https'])[0]}://{spec['host']}{spec.get('basePath') or ''}"]
    if servers:
        lines.append("Servers: " + ", ".join(servers))
    if info.get("description"):
        lines.append("\n" + clip(info["description"]))
    groups = {}
    for method, path, operation, _ in operations(spec):
        tag = (operation.get("tags") or ["Other"])[0]
        summary = clip(operation.get("summary") or operation.get("operationId") or "", 120)
        flag = " (deprecated)" if operation.get("deprecated") else ""
        groups.setdefault(tag, []).append(f"- {method} {path}" + (f": {summary}" if summary else "") + flag)
    count = sum(len(group) for group in groups.values())
    lines.append(f"\n{count} endpoints. For one endpoint's parameters, request body and responses, fetch {page.split('#')[0]}#METHOD /path, "
                 f"for example {page.split('#')[0]}#{next(iter(groups.values()))[0][2:].split(':')[0] if groups else 'GET /'}")
    for tag, group in groups.items():
        lines.append(f"\n## {tag}\n")
        lines.extend(group)
    return "\n".join(lines)


def endpoint(spec, method, path):
    """One endpoint's details, or None if the spec has no such endpoint."""
    for found_method, found_path, operation, item in operations(spec):
        if found_method == method.upper() and found_path == path:
            break
    else:
        return None
    lines = [f"## {method.upper()} {path}"]
    if operation.get("summary"):
        lines.append(clip(operation["summary"], 300))
    if operation.get("description") and operation.get("description") != operation.get("summary"):
        lines.append(clip(operation["description"], 2000))
    if operation.get("deprecated"):
        lines.append("Deprecated.")
    parameters = [resolve(spec, parameter) for parameter in (item.get("parameters") or []) + (operation.get("parameters") or [])]
    body = None
    plain = []
    for parameter in parameters:
        if not isinstance(parameter, dict):
            continue
        if parameter.get("in") == "body":
            body = parameter.get("schema")
        else:
            plain.append(parameter)
    if plain:
        lines.append("\n### Parameters\n")
        for parameter in plain:
            kind = parameter.get("type") or (resolve(spec, parameter.get("schema")) or {}).get("type") or ""
            details = ", ".join(part for part in (parameter.get("in"), kind, "required" if parameter.get("required") else "") if part)
            lines.append(f"- {parameter.get('name')} ({details})" + (f": {clip(parameter['description'], 300)}" if parameter.get("description") else ""))
    request = resolve(spec, operation.get("requestBody"))
    if isinstance(request, dict):
        content = request.get("content") or {}
        kind = next(iter(content), None)
        body = (content.get(kind) or {}).get("schema") if kind else None
    if body:
        lines.append("\n### Request body\n")
        lines.extend(fields(spec, body))
    responses = operation.get("responses") or {}
    if responses:
        lines.append("\n### Responses\n")
        for code, response in responses.items():
            response = resolve(spec, response) or {}
            lines.append(f"- {code}: {clip(response.get('description'), 300)}")
            schema = response.get("schema") or next((value.get("schema") for value in (response.get("content") or {}).values() if isinstance(value, dict)), None)
            if schema:
                lines.extend("  " + line for line in fields(spec, schema))
    if len(lines) > MAX_LINES:
        lines = lines[:MAX_LINES] + [f"[{len(lines) - MAX_LINES} more lines left out]"]
    return "\n".join(lines)


def resolve(spec, value, seen=()):
    """Follows a local $ref such as #/components/schemas/Quote."""
    while isinstance(value, dict) and isinstance(value.get("$ref"), str):
        reference = value["$ref"]
        if not reference.startswith("#/") or reference in seen:
            return {}
        seen = (*seen, reference)
        target = spec
        for part in reference[2:].split("/"):
            target = target.get(part.replace("~1", "/").replace("~0", "~")) if isinstance(target, dict) else None
        value = target
    return value


def fields(spec, schema, depth=0, seen=()):
    """A schema as nested lines: name (type, required): description."""
    reference = schema.get("$ref") if isinstance(schema, dict) else None
    if reference in seen:
        return ["  " * depth + "(the same object again)"]
    seen = (*seen, reference) if reference else seen
    schema = resolve(spec, schema)
    if not isinstance(schema, dict):
        return []
    for combined in ("allOf", "oneOf", "anyOf"):
        if isinstance(schema.get(combined), list):
            lines = [] if combined == "allOf" else ["  " * depth + f"({combined}: one of these)"]
            for part in schema[combined]:
                lines.extend(fields(spec, part, depth, seen))
            return lines
    if schema.get("type") == "array" or "items" in schema:
        items = resolve(spec, schema.get("items")) or {}
        if isinstance(items, dict) and (items.get("properties") or items.get("allOf")):
            return ["  " * depth + "(array of objects)"] + fields(spec, schema.get("items"), depth, seen)
        return ["  " * depth + f"(array of {describe(items, spec)})"]
    properties = schema.get("properties") or {}
    if not properties:
        return ["  " * depth + f"({describe(schema, spec)})"]
    required = set(schema.get("required") or [])
    lines = []
    for name, value in properties.items():
        value_resolved = resolve(spec, value) or {}
        line = "  " * depth + f"- {name} ({describe(value_resolved, spec)}{', required' if name in required else ''})"
        if value_resolved.get("description"):
            line += ": " + clip(value_resolved["description"], 200)
        lines.append(line)
        nested = value_resolved.get("properties") or (resolve(spec, value_resolved.get("items")) or {}).get("properties")
        if nested and depth < DEPTH:
            lines.extend(fields(spec, value, depth + 1, seen))
    return lines


def describe(schema, spec=None):
    schema = resolve(spec, schema) if spec else schema
    if not isinstance(schema, dict):
        return "any"
    kind = schema.get("type") or ("object" if schema.get("properties") else "any")
    if isinstance(kind, list):
        kind = "/".join(str(part) for part in kind)
    if kind == "array":
        kind = f"array of {describe(schema.get('items') or {}, spec)}"
    if schema.get("format"):
        kind += f", {schema['format']}"
    if schema.get("enum"):
        kind += ", one of " + ", ".join(str(value) for value in schema["enum"][:12]) + (" …" if len(schema["enum"]) > 12 else "")
    if schema.get("nullable") or schema.get("x-nullable"):
        kind += ", nullable"
    return kind
