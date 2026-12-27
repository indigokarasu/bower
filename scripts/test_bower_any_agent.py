"""Bower without Hermes: where files go, the list of documents, the connector and the MCP server.

Every document here is made up and Drive is played by a stand-in: no test uses the network. One
test needs a copy of the Chronicle repository, named in CHRONICLE_REPO, and one the `mcp`
package; each is skipped without it.
"""
import asyncio
import io
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import bower_catalog  # noqa: E402
import bower_connector  # noqa: E402
import bower_paths  # noqa: E402

FOLDERS = [("f1", "Home", "root"), ("f2", "Leases", "f1"), ("f3", "Bookcase", "root"), ("f4", "Novels", "f3"), ("a", "A", "b"), ("b", "B", "a")]
FILES = [("d1", "Lease 2031.pdf", "application/pdf", "f2", "me"), ("d2", "Kiln notes", "application/vnd.google-apps.document", "root", "me"),
         ("d3", "A long novel", "application/pdf", "f4", "me"), ("d4", "Shared budget", "application/vnd.google-apps.spreadsheet", "a", "Robin Samplewood")]
TEXT = {"d1": "The tenant may renew the lease for one year. " + "Filler about paint. " * 200 + "The deposit is returned in thirty days.",
        "d2": "Fire the kiln slowly. The lease on the studio ends in May."}


class Drive:
    """files().list() over the lists above, two to a page."""

    def files(self):
        return self

    def list(self, q, pageToken=None, **_):
        if "mimeType='%s' and" % bower_catalog.FOLDER in q:
            rows = [{"id": i, "name": n, "parents": [p]} for i, n, p in FOLDERS]
        else:
            rows = [{"id": i, "name": n, "mimeType": m, "parents": [p], "owners": [{"displayName": o}], "modifiedTime": "2031-02-0%dT10:00:00Z" % (k + 1),
                     "createdTime": "2030-01-01T10:00:00Z", "webViewLink": "https://docs.example.com/" + i}
                    for k, (i, n, m, p, o) in enumerate(FILES) if o == "me" or "'me' in owners" not in q]
        at = int(pageToken or 0)
        self.answer = {"files": rows[at:at + 2], **({"nextPageToken": str(at + 2)} if at + 2 < len(rows) else {})}
        return self

    def execute(self):
        return self.answer


@pytest.fixture
def home(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("BOWER_", "HERMES_", "OCAS_")):
            monkeypatch.delenv(k)
    monkeypatch.setenv("BOWER_HOME", str(tmp_path))
    c = sqlite3.connect(tmp_path / "drive_content.db")
    c.execute("CREATE TABLE document_content (file_id TEXT PRIMARY KEY, content TEXT, chars INTEGER, status TEXT, extracted_at TEXT)")
    c.executemany("INSERT INTO document_content VALUES(?,?,?,'ok','2031-01-01')", [(k, v, len(v)) for k, v in TEXT.items()])
    c.commit()
    c.close()
    monkeypatch.setattr(bower_catalog.bower_google, "get_service", lambda *a, **k: Drive())
    monkeypatch.setenv("BOWER_EXCLUDE_FOLDERS", "bookcase, Nothing")
    with redirect_stdout(io.StringIO()):
        bower_catalog.main(["--shared"])
    return tmp_path


def test_where_files_go(tmp_path, monkeypatch):
    for k in ("BOWER_HOME", "BOWER_DATA_DIR", "BOWER_DRIVE_DB", "BOWER_CONTENT_DB", "OCAS_AGENT_ROOT"):
        monkeypatch.delenv(k, raising=False)
    profile = tmp_path / "profiles" / "work"
    data = profile / "commons" / "data" / "ocas-bower"
    data.mkdir(parents=True)
    for home in (tmp_path, profile):                      # a Hermes install, named by its root or by one profile
        monkeypatch.setenv("HERMES_HOME", str(home))
        assert (bower_paths.data_dir(), bower_paths.drive_db()) == (data, str(tmp_path / "data" / "drive.db"))
    monkeypatch.setenv("BOWER_HOME", str(tmp_path / "b"))
    assert (bower_paths.data_dir(), bower_paths.content_db()) == (tmp_path / "b", str(tmp_path / "b" / "drive_content.db"))
    monkeypatch.setenv("BOWER_DRIVE_DB", "~/x.db")
    assert bower_paths.drive_db() == str(Path.home() / "x.db")


def test_the_list_of_documents(home):
    c = sqlite3.connect(home / "drive.db")
    rows = {r[0]: r[1:] for r in c.execute("SELECT file_id, kind, folder, owner, modified_at, length(content) FROM documents")}
    c.close()
    assert set(rows) == {"d1", "d2", "d4"}                 # the excluded folder went with all it holds
    assert rows["d1"] == ("PDF", "Home/Leases", "me", "2031-02-01", len(TEXT["d1"]))
    assert rows["d4"][1] == "B/A"                         # a folder loop ends
    assert (home / "drive.db").stat().st_mode & 0o777 == 0o600
    assert not (home / "drive.db.new").exists()
    assert {r[0] for r in bower_catalog.rows(Drive())} == {"d1", "d2", "d3"}


def test_an_excluded_folder_is_not_read_either(home, monkeypatch):
    """A folder can be excluded after its files were listed and marked for OCR."""
    import bower_content_index as text
    monkeypatch.setattr(text, "DRIVE_DB", str(home / "drive.db"))
    c = sqlite3.connect(home / "drive_content.db")
    c.execute("DELETE FROM document_content")
    assert [r["file_id"] for r in text.pending(c, ["PDF", "Google Doc"], None)] == ["d1", "d2"]
    monkeypatch.setenv("BOWER_EXCLUDE_FOLDERS", " leases ,")
    assert [r["file_id"] for r in text.pending(c, ["PDF", "Google Doc"], None)] == ["d2"]
    c.executemany("INSERT INTO document_content VALUES(?,'',0,'scanned','2031-01-01')", [("d1",), ("d2",), ("d9",)])
    assert text.ocr_pending(c, None) == ["d2"]
    c.close()
    assert bower_connector.connector({}).get("d1") is None


def test_search_and_read(home):
    b = bower_connector.connector({})
    got = b.search("lease deposit")
    assert [r["id"] for r in got] == ["d1", "d2"]
    assert "deposit is returned" in got[0]["text"] and len(got[0]["text"]) < 1400
    assert got[0]["link"] == "https://docs.example.com/d1"
    assert b.search("100%_") == [] and b.search("?!") == [] and b.search("lease", type="event") == []
    assert TEXT["d1"].strip() in b.get("d1")["text"]
    assert b.get("nope") is None
    assert bower_connector.connector({"exclude_folders": ["leases"]}).get("d1") is None
    assert b.health()["records"] == 3


def test_text_read_after_the_list_was_made(home):
    c = sqlite3.connect(home / "drive_content.db")
    c.execute("INSERT INTO document_content VALUES('d4','Glaze costs',11,'ok','2031-03-01')")
    c.commit()
    c.close()
    assert [r["id"] for r in bower_connector.connector({}).search("glaze")] == ["d4"]


def test_from_a_shell(home):
    with redirect_stdout(io.StringIO()) as out:
        assert bower_connector.main(["search", '{"query": "kiln"}']) == 0
    assert json.loads(out.getvalue())[0]["title"] == "Kiln notes"
    with redirect_stderr(io.StringIO()) as err:
        assert bower_connector.main(["health", "--options", '{"db": "/nowhere/drive.db"}']) == 1
    assert "bower_catalog.py" in err.getvalue()


def test_a_sign_in_that_is_missing_says_what_to_do(tmp_path):
    r = subprocess.run([sys.executable, str(HERE / "bower_catalog.py")], capture_output=True, text=True,
                       env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "BOWER_HOME": str(tmp_path)})
    assert r.returncode == 1 and "BOWER_GOOGLE_CREDENTIALS" in r.stderr


def test_it_conforms(home):
    repo = os.environ.get("CHRONICLE_REPO", "")
    if not os.path.isfile(os.path.join(repo, "engine", "conformance.py")):
        pytest.skip("set CHRONICLE_REPO to a copy of the Chronicle repository to run this")
    sys.path.insert(0, repo)
    try:
        from engine.conformance import check
        assert check(bower_connector.connector, {"db": str(home / "drive.db")}) == []
    finally:
        sys.path.remove(repo)


def test_mcp_tools(home):
    pytest.importorskip("mcp")
    import bower_mcp
    app = bower_mcp.server({"db": str(home / "drive.db")})
    tools = asyncio.run(app.list_tools())
    assert {t.name for t in tools} == {"drive_search", "drive_read", "drive_status"}
    assert all(t.annotations.readOnlyHint for t in tools)
    assert "deposit is returned" in str(asyncio.run(app.call_tool("drive_search", {"query": "deposit"})))
    assert "tenant may renew" in str(asyncio.run(app.call_tool("drive_read", {"id": "d1"})))


def test_mcp_over_http_wants_the_token(monkeypatch):
    import bower_mcp
    sent = []

    async def app(scope, receive, send):
        sent.append("in")

    async def send(m):
        sent.append(m.get("status"))
    for header, want in ((b"", [401, None]), (b"Bearer wrong", [401, None]), (b"Bearer right", ["in"])):
        sent.clear()
        asyncio.run(bower_mcp.guarded(app, "right")({"type": "http", "headers": [(b"authorization", header)]}, None, send))
        assert sent == want
    monkeypatch.setenv("BOWER_MCP_TOKEN", "short")
    with redirect_stderr(io.StringIO()):
        assert bower_mcp.main(["--http", "127.0.0.1:0"]) == 2


def test_undo_leaves_later_edits_alone(home, monkeypatch):
    import bower_describe
    monkeypatch.setattr(bower_describe, "LEDGER", str(home / "ledger.jsonl"))
    monkeypatch.setattr(bower_describe, "PACE_S", 0)
    now = {"d1": "Bower's words", "d2": "Edited since", "d3": ""}      # d3: the write never arrived

    class Files:
        def files(self):
            return self

        def get(self, fileId, **_):
            self.answer = lambda: {"description": now[fileId]} if now[fileId] else {}
            return self

        def update(self, fileId, body, **_):
            self.answer = lambda: now.update({fileId: body["description"] or "(emptied)"})
            return self

        def execute(self):
            return self.answer()
    for i in now:
        bower_describe.log({"action": "write", "file_id": i, "name": i, "old": "", "new": "Bower's words"})
    for _ in range(2):
        with redirect_stdout(io.StringIO()):
            bower_describe.undo(Files())
        assert now == {"d1": "(emptied)", "d2": "Edited since", "d3": ""}


def test_the_model_address_is_private(monkeypatch):
    import bower_describe
    monkeypatch.delenv("BOWER_MODEL_ALLOW_HTTP", raising=False)
    assert bower_describe.private_enough("https://model.example.com/v1")
    assert bower_describe.private_enough("http://127.0.0.1:8080/v1")
    assert not bower_describe.private_enough("http://model.example.com/v1")
    assert not bower_describe.private_enough("http://localhost.example.com/v1")
    monkeypatch.setenv("BOWER_MODEL_ALLOW_HTTP", "1")
    assert bower_describe.private_enough("http://model.example.com/v1")
