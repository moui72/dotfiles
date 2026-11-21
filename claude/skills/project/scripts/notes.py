"""The note format, in one place, so the command-line tool and the hooks can't disagree about it.

A note is markdown with `---` frontmatter. The frontmatter is a flat `key: value` list; a value may
be an inline list (`[a, b]`) or a block list (`- a` lines under the key). The managed table sits
between the BEGIN and END markers.
"""
import re
import unicodedata
from datetime import datetime

BEGIN, END = "<!-- jira:stories -->", "<!-- /jira:stories -->"  # marker names kept for existing notes
KEY_RE = r"[A-Z][A-Z0-9]*-\d+"
LISTS = ("aliases", "repos")  # always read as lists, however they were written
HEADER = "| key | status | synced | summary | assignee |\n|---|---|---|---|---|"


class BadNote(Exception):
    """A note the tool can't safely read or write. The message names the file and the problem."""


def split(text):
    """-> (meta, body), or None when the text has no frontmatter (so it isn't a note)."""
    m = re.match(r"---\n(.*?)\n---\n?(.*)", text, re.S)
    if not m:
        return None
    meta, last = {}, None
    for line in m.group(1).splitlines():
        item = re.match(r"\s+-\s+(.*)$", line)
        if item and last:  # a block-list item under the previous key
            if not isinstance(meta[last], list):
                meta[last] = [meta[last]] if meta[last] else []
            meta[last].append(item.group(1).strip().strip("\"'"))
            continue
        k, sep, v = line.partition(":")
        if not sep or not k.strip():
            continue
        last, v = k.strip(), v.strip()
        meta[last] = [x.strip().strip("\"'") for x in v[1:-1].split(",") if x.strip()] if v.startswith("[") and v.endswith("]") else v
    for k in LISTS:
        if not isinstance(meta.get(k, []), list):
            meta[k] = [meta[k]] if meta[k] else []
    return meta, m.group(2)


def load(path):
    """-> (meta, body) with `title` always set. Raises BadNote when the file isn't a note."""
    parts = split(path.read_text())
    if parts is None:
        raise BadNote(f"{path}: no frontmatter, so it isn't a project note")
    parts[0].setdefault("title", path.stem)
    if not parts[0]["title"]:
        parts[0]["title"] = path.stem
    return parts


def when(meta, key, path="note"):
    """A frontmatter timestamp as an aware datetime, or None when the key is absent or empty."""
    raw = meta.get(key)
    if not raw:
        return None
    try:
        t = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        raise BadNote(f"{path}: `{key}: {raw}` isn't a timestamp like 2026-01-02T03:04:05-05:00") from None
    return t if t.tzinfo else t.astimezone()


def stale_days(meta):
    try:
        return int(meta.get("stale_days") or 7)
    except ValueError:
        return 7


def _cells(line):
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def read_table(text):
    """Managed table -> ({key: {"status", "synced", "summary", "assignee"}}, [lines that look like rows but can't be read])."""
    block = text.split(BEGIN, 1)[1].split(END, 1)[0] if BEGIN in text else ""
    rows, bad = {}, []
    for line in block.splitlines():
        if not line.strip().startswith("|") or not line.strip("|-: \t"):
            continue  # not a table line, or the header's separator
        cells = _cells(line)
        if cells[0].lower() == "key":
            continue
        key = re.fullmatch(rf"\[?({KEY_RE})\]?(?:\(.*\))?", cells[0])  # a bare key, or a markdown link to one
        if key and len(cells) in (4, 5):
            rows[key.group(1)] = {"status": cells[1], "synced": cells[2], "summary": cells[3],
                                  "assignee": cells[4] if len(cells) == 5 else None}
        else:
            bad.append(line.strip())
    return rows, bad


def render_table(rows):
    cell = lambda v: str(v).replace("|", "\\|")  # noqa: E731
    return "\n".join([HEADER] + [f"| {k} | {cell(r['status'])} | {cell(r['synced'])} | {cell(r['summary'])} | {cell(r.get('assignee') or '?')} |"
                                 for k, r in rows.items()])


def check_writable(text, path="note"):
    """Raise BadNote if rewriting the managed table could lose something."""
    if "<<<<<<< " in text or "\n>>>>>>> " in text:
        raise BadNote(f"{path}: has git conflict markers; resolve them first")
    if text.count(BEGIN) != 1 or text.count(END) != 1:
        raise BadNote(f"{path}: needs exactly one managed table, between `{BEGIN}` and `{END}` on their own lines")
    bad = read_table(text)[1]
    if bad:
        raise BadNote(f"{path}: can't read this table row, so writing the table would drop it; fix it first: {bad[0]}")


def is_closed(status, profile):
    return status.strip().lower() in {s.lower() for s in profile["done_statuses"]}


def is_active(meta):
    """False once a project is finished or shelved: it leaves the session index, the report and sync-all."""
    return (meta.get("status") or "").strip().lower() not in ("done", "archived", "closed", "canceled", "cancelled")


def slug(text, limit=None):
    """A file name from a title: ASCII, lowercase, hyphens. Accents are folded (é -> e). May be empty."""
    plain = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")
    return s[:limit].strip("-") if limit else s
