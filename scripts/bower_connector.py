#!/usr/bin/env python3
"""Bower as a connector: search the documents in Google Drive from any agent, with or without Chronicle.

It reads the files Bower keeps, drive.db and drive_content.db, and a passage index if you have one.
It never talks to Google and cannot move, rename or change a file. Standard library only.

From a shell (or any agent that can run a command):

    python3 scripts/bower_connector.py search '{"query": "lease renewal"}'
    python3 scripts/bower_connector.py get '{"id": "FILE_ID"}'

From Chronicle, name this file as a connector. The methods are its connector interface,
version 1: https://github.com/indigokarasu/chronicle-agent-context-and-memory/blob/main/docs/connectors.md

Options, all of them optional; one that is not in this list is refused:
    db                drive.db, the list of documents (default: where Bower keeps it)
    content           drive_content.db, their text (default: beside it)
    index             a passage index: a database with the text of files in overlapping pieces. It adds longer
                      text, and files of kinds that Bower doesn't list (references/any-agent.md has the tables)
    exclude_folders   folder names or paths to leave out, with all they hold (added to $BOWER_EXCLUDE_FOLDERS)
    exclude_files     ids of single files to leave out
"""
import argparse
import bisect
import json
import math
import os
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

OPTIONS = ("db", "content", "index", "exclude_folders", "exclude_files")
COLUMNS = ("file_id", "name", "kind", "folder", "owner", "modified_at", "created_at", "web_link", "description")
LISTED = {"Google Doc", "Google Sheet", "Google Slides", "Drawing", "Form", "PDF"}      # the kinds bower_catalog.py lists
SHEETS = ("Google Sheet", "Excel")
ONCE = 40000              # where Bower cut a text before 1.7; a text of just this length was cut
INDEXED = 250000          # where an index cuts one, unless its table `meta` has another `max_chars`
MANY = 100                # so many files changed on one day: that was a copy or a sync, not news about each
PASSAGES = 600            # enough of Chronicle's passages for the longest text
BLOCK = 850               # characters of a sheet under one line of column names: one of Chronicle's passages


def defaults():
    """The places bower_paths.py knows, when that file is here too."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import bower_paths
    except ImportError:
        return None, None
    finally:
        sys.path.pop(0)
    return bower_paths.drive_db(), bower_paths.content_db()


def names(value, option):
    """A list of names. One name alone, or several with commas, as in the environment variable, will do."""
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, (list, tuple, set)) or not all(isinstance(v, str) for v in value):
        raise ValueError("%s is a list of names" % option)
    return {v.strip() for v in value} - {""}


def on_the_way(folder, names):
    """Is one of these folders, "Leases" or "Home/Leases", on the way to a file at "Home/Leases/2031"?"""
    def way(p):
        return "/%s/" % "/".join(x.strip() for x in str(p or "").lower().split("/"))
    return any(way(n.strip("/ ")) in way(folder) for n in names)


# ---- text

def before_number(text, at):
    """`at`, or the start of the number that a cut there would go through. Half a number says nothing, and a
    program that hides account numbers does not recognize it."""
    if 0 < at < len(text) and re.match(r"[\d\W_]{0,60}\d", text[at:at + 61]):
        m = re.search(r"\d[\d\W_]{0,60}\Z", text[max(0, at - 200):at])
        if m:
            return at - len(m.group())
    return at


def whole_end(text):
    """A text that was cut, without the number it may have been cut in."""
    return text[:-200] + re.sub(r"\d[\d\W_]{0,60}\Z", "", text[-200:])


def joined(pieces):
    """Overlapping pieces, (where it starts, its text) in order, as the one text they were cut from.

    An index may have trimmed the space around a piece, which makes its place a little wrong. So the words
    decide: a piece goes where its beginning and the end of the text so far are the same."""
    text, end = "", 0
    for start, piece in pieces:
        start, piece = start or 0, piece or ""
        over = end - start                                  # as many characters should be the same
        if not text:
            text = piece
        elif over < -3:                                     # something is missing: half a number on either side goes too
            text = whole_end(text) + "\n" + re.sub(r"\A[\d\W_]{0,60}\d+", "", piece)
        elif over <= 0:
            text += (" " if over else "") + piece
        else:
            same = next((n for n in range(min(over, len(piece)), max(over - 20, 0), -1) if text.endswith(piece[:n])), None)
            if same is None:
                if piece in text[-over - 20:]:              # all of it is there already
                    continue
                same = over if over > 3 else 0
                piece = piece if same else " " + piece
            else:
                start = end - same
            text += piece[same:]
        end = max(end, start + len(piece))
    return text


def rows_of(text, quoted):
    """The rows of a sheet. In CSV a cell in quotes can have several lines."""
    row = ""
    for line in text.split("\n"):
        row = row + "\n" + line if row else line
        if quoted and row.count('"') % 2 and len(row) < 5000:
            continue
        if row.strip():
            yield re.sub(r"\n\s*\n+", "\n", row).strip("\n")
        row = ""
    if row.strip():
        yield re.sub(r"\n\s*\n+", "\n", row).strip("\n")


def column_names(rows):
    """The first of these rows that names columns: two cells or more, short ones, most of them words."""
    for row, below in zip(rows, rows[1:] + [""]):
        cells = [c.strip(' "') for c in re.split(r"[,\t]", row)]
        cells = [c for c in cells if c]
        if len(cells) == 1 and re.search(r"\d", below) and not re.search(r"[,\t]", below):      # an index can turn tabs into spaces
            cells = cells[0].split() if cells[0].count(" ") > 1 else cells
        if len(cells) > 1 and len(row) < 40 * len(cells) and sum(bool(re.search(r"[^\W\d_]", c)) for c in cells) >= 0.7 * len(cells):
            return row
    return None


def with_columns(text, quoted=True):
    """A long sheet in blocks, each with the names of the columns above it: a passage from row 900 still says
    what its numbers are."""
    out = []
    for part in re.split(r"(?m)^(?=Sheet: )", text):        # Bower's own mark for one of several sheets in a file
        rows = list(rows_of(part, quoted)) if len(part) > BLOCK else []
        head = column_names([r for r in rows[:7] if not r.startswith("Sheet: ")])
        if not head:
            out.append(part.strip())
            continue
        lead = "columns: " + " ".join(head.split("\n"))
        if len(lead) > 300:
            lead = re.sub(r"[^,\t ]*\Z", "", lead[:300]) + "..."
        block, size = [], 0
        for r in rows:
            if block and size + len(r) > BLOCK:
                out.append("\n".join(block))
                block, size = [lead], len(lead) + 1
            block.append(r)
            size += len(r) + 1
        out.append("\n".join(block))
    return "\n\n".join(p for p in out if p)


class Store(sqlite3.Connection):
    """The databases, open for reading. `body` is a document's text as SQL."""
    body = "coalesce(d.content, '')"


class Bower:
    def __init__(self, options):
        unknown = sorted(set(options) - set(OPTIONS))
        if unknown:
            raise ValueError("unknown option %s: the options are %s" % (", ".join(unknown), ", ".join(OPTIONS)))
        db, content = defaults() if not options.get("db") else (options["db"], None)
        if not db:
            raise ValueError("db is required: the path of drive.db")
        self.db = Path(db).expanduser()
        self.content = Path(options.get("content") or content or self.db.with_name("drive_content.db")).expanduser()
        self.index = Path(options["index"]).expanduser() if options.get("index") else None
        self.exclude = names(os.environ.get("BOWER_EXCLUDE_FOLDERS", ""), "BOWER_EXCLUDE_FOLDERS") | names(options.get("exclude_folders") or [], "exclude_folders")
        self.without = names(options.get("exclude_files") or [], "exclude_files")

    # ---- what there is

    def _open(self):
        if not self.db.is_file():
            raise FileNotFoundError("no list of documents at %s: run bower_catalog.py first" % self.db)
        c = sqlite3.connect("%s?mode=ro" % self.db.resolve().as_uri(), uri=True, timeout=30, factory=Store)
        c.row_factory = sqlite3.Row
        # text read since the list was built is only in drive_content.db; the list has a copy of the rest
        if self.content.is_file():
            c.execute("ATTACH DATABASE ? AS t", ("%s?mode=ro" % self.content.resolve().as_uri(),))
            c.body = "coalesce((SELECT x.content FROM t.document_content x WHERE x.file_id = d.file_id), d.content, '')"
        if self.index:
            if not self.index.is_file():
                raise FileNotFoundError("no passage index at %s" % self.index)
            c.execute("ATTACH DATABASE ? AS i", ("%s?mode=ro" % self.index.resolve().as_uri(),))
        return c

    @staticmethod
    def _has(c, place, table):
        return bool(c.execute("SELECT 1 FROM %s.sqlite_master WHERE type='table' AND name=?" % place, (table,)).fetchone())

    def _files(self, c):
        """({id: file}, how many the options leave out). Every method starts here, so what is left out is left out of all."""
        files = {r["file_id"]: dict(r) for r in c.execute("SELECT %s FROM documents WHERE file_id IS NOT NULL" % ", ".join(COLUMNS))}
        exclude = set(self.exclude)
        if self._has(c, "main", "excluded"):                # folders that bower_catalog.py was told to leave out
            exclude |= {r[0] for r in c.execute("SELECT folder FROM excluded")}
        out = {i for i, f in files.items() if on_the_way(f["folder"], exclude)}
        if self.index:
            # drive.db decides about the kinds it lists: one of those that is only in the index has left Drive, or was excluded
            kinds = LISTED | {f["kind"] for f in files.values()}
            for r in c.execute("SELECT file_id, name, kind, folder, modified_at, web_link FROM i.files WHERE file_id IS NOT NULL"):
                if r["file_id"] not in files and r["kind"] not in kinds:
                    files[r["file_id"]] = {**dict.fromkeys(COLUMNS), **dict(r)}
                    if exclude and r["folder"] is None:     # nobody knows where it is
                        out.add(r["file_id"])
                if on_the_way(r["folder"], exclude):        # drive.db can be a day older than a move
                    out.add(r["file_id"])
        days = Counter(str(f["modified_at"])[:10] for f in files.values())
        for f in files.values():                            # a file's day is when it last changed
            made, changed = f["created_at"] or "", f["modified_at"] or ""
            f["when"] = made if made and (not changed or (days[changed[:10]] >= MANY and made < changed)) else changed
        out = (out | self.without) & set(files)
        return {i: files[i] for i in sorted(files) if i not in out}, len(out)

    def _cut(self, c):
        """Ids of files that were longer than what was kept of them: (in drive_content.db, in the index)"""
        short, long = set(), set()
        if self.content.is_file() and self._has(c, "t", "cut"):
            short = {r[0] for r in c.execute("SELECT file_id FROM t.cut")}
        if self.index:
            most = c.execute("SELECT value FROM i.meta WHERE key = 'max_chars'").fetchone() if self._has(c, "i", "meta") else None
            long = {r[0] for r in c.execute("SELECT file_id FROM i.files WHERE chars >= ?", (int(most[0]) if most else INDEXED,))}
        return short, long

    def _texts(self, c, files, ids):
        """{id: the longest text there is of the file}, and the ids of those that were cut."""
        got, cut, (short, long) = {}, set(), self._cut(c)
        for at in range(0, len(ids), 500):
            part = ids[at:at + 500]
            marks, pieces = ",".join("?" * len(part)), {}
            read = {r[0]: r[1] for r in c.execute("SELECT d.file_id, %s FROM documents d WHERE d.file_id IN (%s)" % (c.body, marks), part)}
            if self.index:
                for r in c.execute("SELECT file_id, start_char, text FROM i.chunks WHERE file_id IN (%s) ORDER BY file_id, idx" % marks, part):
                    pieces.setdefault(r[0], []).append((r[1], r[2]))
            for i in part:
                text, other = read.get(i) or "", joined(pieces.get(i, ()))
                was_cut = i in short or len(text) == ONCE
                # an index squeezes blank space, so its text of the same file is a little shorter
                if not text.strip() or len(other) > (len(" ".join(text.split())) if was_cut else len(text) + 200):
                    text, was_cut = other, i in long
                if was_cut:
                    text = whole_end(text)
                    cut.add(i)
                got[i] = with_columns(text, files[i]["kind"] == "Google Sheet") if files[i]["kind"] in SHEETS else text
        return got, cut

    @staticmethod
    def _record(r, body):
        head = ["%s: %s" % (k, r[k]) for k in ("kind", "folder", "owner", "description") if r[k]]
        out = {"id": r["file_id"], "type": "document", "title": r["name"] or "(no name)",
               "text": "\n".join(head) + ("\n\n" + body if body else "")}
        for k, v in (("when", r["when"]), ("updated", r["modified_at"])):
            if v:
                out[k] = v
        if str(r["web_link"] or "").startswith("https://"):
            out["link"] = r["web_link"]
        if r["folder"]:
            out["source_ref"] = r["folder"]
        return out

    # ---- the interface

    def describe(self):
        return {"interface": 1, "name": "bower", "version": "1.1", "title": "Google Drive documents",
                "about": "Documents in Google Drive: name, folder, owner, dates and the text inside.",
                "record_types": ["document"], "supports": ["describe", "health", "get", "search", "changes"],
                "suggest": {"by_date": False, "passages": PASSAGES}}

    def health(self):
        c = self._open()
        try:
            files, left_out = self._files(c)
            texts, cut = set(), set()
            for at in range(0, len(files), 200):            # a few at a time: the whole text of a Drive is a lot to hold
                got, short = self._texts(c, files, list(files)[at:at + 200])
                texts |= {i for i, t in got.items() if t.strip()}
                cut |= short
        finally:
            c.close()
        days = sorted(str(f["created_at"] or f["modified_at"])[:10] for f in files.values() if f["created_at"] or f["modified_at"])
        coverage = {"cut": len(cut), "without_text": len(files) - len(texts), "left_out": left_out,
                    "unnamed": sum(not f["name"] for f in files.values())}
        return {"ok": True, "records": len(files), "as_of": max((f["modified_at"] or "" for f in files.values()), default=""),
                "detail": "%d of them have text to search" % len(texts),
                "coverage": {**({"from": days[0]} if days else {}), **coverage}}

    def get(self, id):
        c = self._open()
        try:
            files, _out = self._files(c)
            i = str(id)
            return self._record(files[i], self._texts(c, files, [i])[0][i]) if i in files else None
        finally:
            c.close()

    def search(self, query, limit=20, type=None):
        """Documents that hold the words, rare words counting more, each with the passage that fits best."""
        words = list(dict.fromkeys(w for w in re.findall(r"\w+", str(query).lower()) if len(w) > 1))[:20]
        if not words or type not in (None, "", "document"):
            return []
        like, args = " OR ".join(["%s LIKE ?"] * len(words)), ["%" + w + "%" for w in words]
        c = self._open()
        try:
            files, _out = self._files(c)
            counts = [{}, {}]                               # in the texts, and in the pieces of the index: the higher one counts
            looks = [(counts[0], "SELECT file_id, body FROM (SELECT d.file_id, %s AS body FROM documents d) WHERE " % c.body + like.replace("%s", "body"))]
            if self.index:
                looks.append((counts[1], "SELECT file_id, text FROM i.chunks WHERE " + like.replace("%s", "text")))
            for found, sql in looks:
                for i, text in c.execute(sql, args):
                    if i in files:
                        low, n = text.lower(), found.setdefault(i, dict.fromkeys(words, 0))
                        for w in words:
                            n[w] += low.count(w)
            hits, seen = {}, dict.fromkeys(words, 0)
            for i, f in files.items():
                head = " ".join(str(f[k] or "") for k in ("name", "folder", "description")).lower()
                got = {w: min(max(n.get(i, {}).get(w, 0) for n in counts), 5) / 5 + 2 * (w in head) for w in words}
                got = {w: n for w, n in got.items() if n}
                for w in got:
                    seen[w] += 1
                if got:
                    hits[i] = got
            worth = {w: math.log(1 + len(files) / (1 + n)) for w, n in seen.items()}
            best = [i for _s, i in sorted((-sum((1 + n) * worth[w] for w, n in got.items()), i) for i, got in hits.items())[:int(limit)]]
            texts, _cut = self._texts(c, files, best)
        finally:
            c.close()
        return [self._record(files[i], self._passage(texts[i], words, worth)) for i in best]

    @staticmethod
    def _passage(body, words, worth, size=1200):
        if len(body) <= size:
            return body
        low = body.lower()
        starts = {max(0, m.start() - size // 4) for w in words for m in list(re.finditer(re.escape(w), low))[:50]} or {0}
        at = max(sorted(starts), key=lambda s: sum(worth[w] for w in words if w in low[s:s + size]))
        at, to = before_number(body, at), before_number(body, at + size)
        return ("... " if at else "") + body[at:to].strip() + (" ..." if to < len(body) else "")

    def changes(self, since=None, limit=100):
        """Every document, page by page: a file taken out of Drive leaves the list and no other trace."""
        c = self._open()
        try:
            files, _out = self._files(c)
            ids = list(files)
            at = bisect.bisect_right(ids, since) if since else 0
            page = ids[at:at + int(limit)]
            more = at + len(page) < len(ids)
            texts, _cut = self._texts(c, files, page)
        finally:
            c.close()
        return {"records": [self._record(files[i], texts[i]) for i in page], "next": page[-1] if more else None, "more": more, "full": True}


def connector(options):
    return Bower(options)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Search the documents Bower lists, as JSON. It never changes one.")
    ap.add_argument("method", choices=["describe", "health", "get", "search", "changes"])
    ap.add_argument("arguments", nargs="?", default="{}", help='a JSON object, such as {"query": "..."} or {"id": "..."}')
    ap.add_argument("--options", default=os.environ.get("BOWER_CONNECTOR_OPTIONS", "{}"),
                    help='a JSON object, such as {"db": "/path/to/drive.db"}; default $BOWER_CONNECTOR_OPTIONS')
    a = ap.parse_args(argv)
    try:
        out = getattr(connector(json.loads(a.options)), a.method)(**json.loads(a.arguments))
    except (OSError, ValueError, TypeError, sqlite3.Error) as e:
        print("error: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
