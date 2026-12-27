#!/usr/bin/env python3
"""Bower as a connector: search the documents in Google Drive from any agent, with or without Chronicle.

It reads the two files Bower keeps, drive.db and drive_content.db. It never talks to Google and
cannot move, rename or change a file. Standard library only.

From a shell (or any agent that can run a command):

    python3 scripts/bower_connector.py search '{"query": "lease renewal"}'
    python3 scripts/bower_connector.py get '{"id": "FILE_ID"}'

From Chronicle, name this file as a connector. The methods are its connector interface,
version 1: https://github.com/indigokarasu/chronicle-agent-context-and-memory/blob/main/docs/connectors.md

Options:
    db                drive.db, the list of documents (default: where Bower keeps it)
    content           drive_content.db, their text (default: beside it)
    exclude_folders   folder names to leave out, with all they hold (added to $BOWER_EXCLUDE_FOLDERS)
"""
import argparse
import json
import math
import os
import re
import sqlite3
import sys
from pathlib import Path

COLUMNS = ("file_id", "name", "kind", "folder", "owner", "modified_at", "created_at", "web_link", "description")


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


class Bower:
    def __init__(self, options):
        db, content = defaults() if not options.get("db") else (options["db"], None)
        if not db:
            raise ValueError("db is required: the path of drive.db")
        self.db = Path(db).expanduser()
        self.content = Path(options.get("content") or content or self.db.with_name("drive_content.db")).expanduser()
        names = os.environ.get("BOWER_EXCLUDE_FOLDERS", "").split(",") + list(options.get("exclude_folders") or [])
        self.exclude = {str(f).strip().lower() for f in names} - {""}

    def _open(self):
        if not self.db.is_file():
            raise FileNotFoundError("no list of documents at %s: run bower_catalog.py first" % self.db)
        c = sqlite3.connect("%s?mode=ro" % self.db.resolve().as_uri(), uri=True, timeout=30)
        c.row_factory = sqlite3.Row
        # text read since the list was built is only in drive_content.db; the list has a copy of the rest
        body = "coalesce(d.content, '')"
        if self.content.is_file():
            c.execute("ATTACH DATABASE ? AS t", ("%s?mode=ro" % self.content.resolve().as_uri(),))
            body = "coalesce((SELECT x.content FROM t.document_content x WHERE x.file_id = d.file_id), d.content, '')"
        c.create_function("wanted", 1, lambda f: not self.exclude & {p.strip().lower() for p in (f or "").split("/")}, deterministic=True)
        return c, "SELECT %s, %s AS body FROM documents d WHERE wanted(d.folder)" % (", ".join("d." + x for x in COLUMNS), body)

    def _rows(self, more="", args=()):
        c, sql = self._open()
        try:
            yield from c.execute(sql + more, args)
        finally:
            c.close()

    @staticmethod
    def _record(r, part=None):
        head = ["%s: %s" % (k, v) for k, v in (("kind", r["kind"]), ("folder", r["folder"]), ("owner", r["owner"]),
                                               ("description", r["description"])) if v]
        out = {"id": r["file_id"], "type": "document", "title": r["name"] or "(no name)",
               "text": "\n".join(head) + ("\n\n" + (part if part is not None else r["body"]) if r["body"] else "")}
        for k, v in (("when", r["created_at"]), ("updated", r["modified_at"])):
            if v:
                out[k] = v
        if str(r["web_link"] or "").startswith("https://"):
            out["link"] = r["web_link"]
        if r["folder"]:
            out["source_ref"] = r["folder"]
        return out

    def describe(self):
        return {"interface": 1, "name": "bower", "version": "1.0", "title": "Google Drive documents",
                "about": "Documents in Google Drive: name, folder, owner, dates and the text inside.",
                "record_types": ["document"], "supports": ["describe", "health", "get", "search", "changes"]}

    def health(self):
        rows = [(len(r["body"]) > 0, r["modified_at"] or "") for r in self._rows()]
        return {"ok": True, "records": len(rows), "as_of": max((d for _b, d in rows), default=""),
                "detail": "%d of them have text to search" % sum(b for b, _d in rows)}

    def get(self, id):
        return next((self._record(r) for r in self._rows(" AND d.file_id = ?", (str(id),))), None)

    def search(self, query, limit=20, type=None):
        """Documents that hold the words, rare words counting more, each with the passage that fits best."""
        words = list(dict.fromkeys(w for w in re.findall(r"\w+", str(query).lower()) if len(w) > 1))[:20]
        if not words or type not in (None, "", "document"):
            return []
        like = " AND (%s)" % " OR ".join("(d.name || ' ' || coalesce(d.folder,'') || ' ' || coalesce(d.description,'') || ' ' || body) LIKE ?"
                                          for _ in words)
        found, seen = [], dict.fromkeys(words, 0)
        c, sql = self._open()
        try:
            total = c.execute("SELECT count(*) FROM documents").fetchone()[0]
            for r in c.execute("SELECT * FROM (%s) d WHERE 1=1%s" % (sql, like), ["%" + w + "%" for w in words]):
                text = r["body"].lower()
                head = " ".join(str(r[k] or "") for k in ("name", "folder", "description")).lower()
                hits = {w: (min(text.count(w), 5) / 5 + 2 * (w in head)) for w in words}
                hits = {w: n for w, n in hits.items() if n}
                for w in hits:
                    seen[w] += 1
                if hits:
                    found.append((hits, r["file_id"]))
            worth = {w: math.log(1 + total / (1 + n)) for w, n in seen.items()}
            best = sorted(((-sum((1 + n) * worth[w] for w, n in hits.items()), fid) for hits, fid in found))[:int(limit)]
            rows = {r["file_id"]: r for r in c.execute(sql + " AND d.file_id IN (%s)" % ",".join("?" * len(best)), [f for _s, f in best])}
        finally:
            c.close()
        return [self._record(rows[f], self._passage(rows[f]["body"], words, worth)) for _s, f in best]

    @staticmethod
    def _passage(body, words, worth, size=1200):
        if len(body) <= size:
            return body
        low = body.lower()
        starts = {max(0, m.start() - size // 4) for w in words for m in list(re.finditer(re.escape(w), low))[:50]} or {0}
        at = max(sorted(starts), key=lambda s: sum(worth[w] for w in words if w in low[s:s + size]))
        return ("... " if at else "") + body[at:at + size].strip() + (" ..." if at + size < len(body) else "")

    def changes(self, since=None, limit=100):
        """Every document, page by page: a file taken out of Drive leaves the list and no other trace."""
        rows = list(self._rows(" AND d.file_id > ? ORDER BY d.file_id LIMIT ?", (since or "", int(limit) + 1)))
        more, rows = len(rows) > int(limit), rows[:int(limit)]
        return {"records": [self._record(r) for r in rows], "next": rows[-1]["file_id"] if more else None, "more": more, "full": True}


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
