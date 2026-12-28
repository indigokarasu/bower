#!/usr/bin/env python3
"""List the documents in Google Drive into drive.db, so Bower and any agent can search them.

It reads Drive and changes nothing in it. The list is built anew each time and put in place in
one step, so a reader never sees half of it. Text that bower_content_index.py has read already
is joined in.

    python3 bower_catalog.py                          # your own documents
    python3 bower_catalog.py --shared                 # and those shared with you
    python3 bower_catalog.py --exclude "Old backups"  # leave a folder out, with all it holds

--exclude can be given more than once. BOWER_EXCLUDE_FOLDERS, a comma-separated list, counts for
every script of Bower: those files are not listed, not read and not found.
"""
import argparse
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bower_paths  # noqa: E402
import bower_google  # noqa: E402

KINDS = {
    "application/vnd.google-apps.document": "Google Doc",
    "application/vnd.google-apps.spreadsheet": "Google Sheet",
    "application/vnd.google-apps.presentation": "Google Slides",
    "application/vnd.google-apps.drawing": "Drawing",
    "application/vnd.google-apps.form": "Form",
    "application/pdf": "PDF",
}
FOLDER = "application/vnd.google-apps.folder"
READ_ONLY = "https://www.googleapis.com/auth/drive.readonly"
COLUMNS = ("file_id", "name", "kind", "folder", "owner", "modified_at", "created_at", "web_link", "description", "content")


def listed(svc, query, fields):
    token = None
    while True:
        r = svc.files().list(q=query, pageSize=1000, pageToken=token, spaces="drive",
                             fields="nextPageToken, files(%s)" % fields).execute()
        yield from r.get("files", [])
        token = r.get("nextPageToken")
        if not token:
            return


def folder_path(folders, parent):
    """"Home/Leases" for a folder id. A folder nobody listed ends the path; so does a loop."""
    parts, seen = [], set()
    while parent in folders and parent not in seen:
        seen.add(parent)
        name, parent = folders[parent]
        parts.append(name)
    return "/".join(reversed(parts))


def rows(svc, shared=False, exclude=()):
    folders = {f["id"]: (f["name"], (f.get("parents") or [None])[0])
               for f in listed(svc, "mimeType='%s' and trashed=false" % FOLDER, "id,name,parents")}
    query = "trashed=false and (%s)" % " or ".join("mimeType='%s'" % m for m in KINDS)
    if not shared:
        query += " and 'me' in owners"
    for f in listed(svc, query, "id,name,mimeType,parents,owners(displayName,emailAddress),modifiedTime,createdTime,webViewLink,description"):
        path = folder_path(folders, (f.get("parents") or [None])[0])
        if not bower_paths.left_out(path, exclude):
            owner = (f.get("owners") or [{}])[0]
            yield (f["id"], f.get("name", ""), KINDS[f["mimeType"]], path, owner.get("displayName") or owner.get("emailAddress"),
                   (f.get("modifiedTime") or "")[:10], (f.get("createdTime") or "")[:10], f.get("webViewLink"), f.get("description"))


def write(path, content_db, found, exclude=()):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = {}
    if os.path.exists(content_db):
        c = sqlite3.connect("%s?mode=ro" % Path(content_db).resolve().as_uri(), uri=True)
        text = dict(c.execute("SELECT file_id, content FROM document_content WHERE content > ''"))
        c.close()
    tmp = path.with_name(path.name + ".new")
    tmp.unlink(missing_ok=True)
    os.close(os.open(tmp, os.O_CREAT | os.O_WRONLY, 0o600))
    db = sqlite3.connect(tmp)
    db.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY, %s)" % ", ".join(c + " TEXT" for c in COLUMNS))
    db.execute("CREATE INDEX idx_documents_file ON documents(file_id)")
    n = db.executemany("INSERT INTO documents(%s) VALUES(%s)" % (", ".join(COLUMNS), ",".join("?" * len(COLUMNS))),
                       (r + (text.get(r[0]),) for r in found)).rowcount
    # the search leaves these out as well, also where it reads an index that still has them
    db.execute("CREATE TABLE excluded (folder TEXT)")
    db.executemany("INSERT INTO excluded VALUES(?)", [(x,) for x in exclude])
    db.commit()
    db.close()
    os.replace(tmp, path)
    return max(n, 0)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--shared", action="store_true", help="also list documents that others own")
    ap.add_argument("--exclude", action="append", default=[], metavar="FOLDER", help="a folder name to leave out")
    a = ap.parse_args(argv)
    exclude = a.exclude + bower_paths.excluded_folders()
    svc = bower_google.get_service("drive", "v3", [READ_ONLY])
    n = write(bower_paths.drive_db(), bower_paths.content_db(), rows(svc, a.shared, exclude), exclude)
    print("%d documents listed in %s" % (n, bower_paths.drive_db()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
