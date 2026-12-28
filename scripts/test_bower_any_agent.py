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


def index_of(path, files, size=300, overlap=60, trim=True):
    """A passage index such as someone may keep beside Bower: {id: (name, kind, folder, text)}. It trims the
    space around a piece and notes where the piece began before that."""
    c = sqlite3.connect(path)
    c.executescript("CREATE TABLE files (file_id TEXT PRIMARY KEY, name TEXT, kind TEXT, folder TEXT, modified_at TEXT, web_link TEXT, chars INTEGER);"
                    "CREATE TABLE chunks (id INTEGER PRIMARY KEY, file_id TEXT, idx INTEGER, start_char INTEGER, text TEXT)")
    for i, (name, kind, folder, text) in files.items():
        c.execute("INSERT INTO files VALUES(?,?,?,?,'2031-03-04','https://docs.example.com/' || ?,?)", (i, name, kind, folder, i, len(text)))
        for n, at in enumerate(range(0, max(len(text) - overlap, 1), size - overlap)):
            piece = text[at:at + size]
            c.execute("INSERT INTO chunks(file_id, idx, start_char, text) VALUES(?,?,?,?)", (i, n, at, piece.strip() if trim else piece))
    c.commit()
    c.close()
    return str(path)


def every(b):
    out, since = [], None
    while True:
        r = b.changes(since, 2)
        out, since = out + r["records"], r["next"]
        if not r["more"]:
            return {r["id"]: r for r in out}


STORY = " ".join("On day %d the kiln was at %d degrees and nobody looked." % (n, 900 + n % 37) for n in range(1, 1500))


def test_the_last_page_is_found(home):
    """A text of 80,000 characters: in drive_content.db it ends where Bower once cut it, the index has all of it."""
    ending = " The spare key hangs behind the blue enamel jug."
    c = sqlite3.connect(home / "drive_content.db")
    c.execute("UPDATE document_content SET content=?, chars=40000 WHERE file_id='d2'", (STORY[:40000],))
    c.commit()
    c.close()
    assert len(STORY) > 80000
    before = bower_connector.connector({})
    assert before.search("enamel jug") == [] and before.health()["coverage"]["cut"] == 1
    index = index_of(home / "index.db", {"d2": ("Kiln notes", "Google Doc", "", STORY + ending)})
    b = bower_connector.connector({"index": index})
    got = b.search("where is the spare key, enamel jug")
    assert got[0]["id"] == "d2" and "blue enamel jug." in got[0]["text"]
    assert b.get("d2")["text"].endswith(STORY + ending)     # joined with no gap and no repeat
    assert every(b)["d2"] == b.get("d2")
    assert b.health()["coverage"] == {"from": "2030-01-01", "cut": 0, "without_text": 1, "left_out": 0, "unnamed": 0}


@pytest.mark.parametrize("size,overlap", [(300, 60), (301, 7), (97, 50), (1500, 200), (120, 0)])
@pytest.mark.parametrize("trim", [True, False])
def test_pieces_are_joined_exactly(size, overlap, trim):
    if trim and not overlap:
        pytest.skip("nobody can tell whether there was a space")
    text = STORY[:9000] + "\n\nzzzz zzzz zzzz\n- - - - - - -\n" + "ab " * 200 + "the end"
    pieces = [(at, text[at:at + size].strip() if trim else text[at:at + size]) for at in range(0, len(text) - overlap, size - overlap)]
    got = bower_connector.joined(pieces)
    if trim and overlap < 10:                               # the space between two pieces can only be guessed at
        assert " ".join(got.split()) == " ".join(text.split())
    else:
        assert got == text
    assert bower_connector.joined([]) == "" and bower_connector.joined([(0, "a"), (0, "a")]) == "a"


def test_no_half_numbers():
    """The end of a cut text, a hole in an index, a search result and a part of a long document."""
    number = "9044 1726 3358"
    text = "The meter " + number + " is in the hall"
    first, last = text.index(number), text.index(number) + len(number)
    for at in range(1, len(text)):
        to = bower_connector.before_number(text, at)
        assert to == (first if first < at < last else at)
    assert bower_connector.whole_end("The meter 9044 17") == "The meter "
    assert bower_connector.joined([(0, "The meter 9044 17"), (900, "26 3358 is in the hall")]) == "The meter \n is in the hall"
    assert bower_connector.joined([(0, "The meter 9044 17"), (17, "26 3358 is in the hall")]) == text
    shown = bower_connector.Bower._passage("x " * 594 + number + " y" * 2000, ["x"], {"x": 1})      # 1,200 characters end in the number
    assert shown.endswith("x x ...") and "9044" not in shown


def test_one_source_for_files_of_every_kind(home):
    """The index knows Office files too. It must not bring back what drive.db no longer lists, or what is left out."""
    index = index_of(home / "index.db", {
        "w1": ("Roof quote.docx", "Word", "Home", "Slate costs more than tin."),
        "w2": ("Chapter one.docx", "Word", "Bookcase/Novels", "Slate skies over the harbor."),        # excluded when the list was made
        "w3": ("Stray.docx", "Word", None, "Slate of unknown place."),
        "w4": ("Rent.xlsx", "Excel", "home/leases", "Slate, again."),
        "d3": ("A long novel", "PDF", "Bookcase/Novels", "Slate in the rain."),
        "gone": ("Deleted.pdf", "PDF", "Home", "Slate that left Drive."),
        "gone2": ("The only slides", "Google Slides", "Home", "Slate that left Drive too."),
        "d2": ("Kiln notes", "Google Doc", "", TEXT["d2"])})
    b = bower_connector.connector({"index": index})
    assert set(every(b)) == {"d1", "d2", "d4", "w1", "w4"} == {r["id"] for r in b.search("slate lease budget roof")}
    assert every(b)["w1"] == {"id": "w1", "type": "document", "title": "Roof quote.docx", "text": "kind: Word\nfolder: Home\n\nSlate costs more than tin.",
                              "when": "2031-03-04", "updated": "2031-03-04", "link": "https://docs.example.com/w1", "source_ref": "Home"}
    assert [b.get(i) for i in ("w2", "w3", "d3", "gone", "gone2")] == [None] * 5
    for more, left in (({"exclude_folders": ["Home/Leases"]}, {"d2", "d4", "w1"}), ({"exclude_folders": "leases, B"}, {"d2", "w1"}),
                       ({"exclude_files": ["w1", "d1"]}, {"d2", "d4", "w4"})):
        b = bower_connector.connector({"index": index, **more})
        assert set(every(b)) == left == {r["id"] for r in b.search("slate lease budget roof kiln")}
        assert all(b.get(i) is None for i in {"d1", "d2", "d4", "w1", "w4"} - left)
        assert b.health()["records"] == len(left)
    assert "Slate" not in json.dumps([every(b), b.search("slate rain harbor")]).replace("Slate, again", "")


def test_the_day_of_a_document(home):
    """When it last changed. After a copy of the whole Drive every file changed that day, so then it is when it was made."""
    assert bower_connector.connector({}).get("d1")["when"] == "2031-02-01"
    c = sqlite3.connect(home / "drive.db")
    c.executemany("INSERT INTO documents(file_id, name, kind, modified_at, created_at) VALUES(?,?,'PDF','2031-02-01','2029-05-05')",
                  [("c%d" % n, "Copy %d" % n) for n in range(100)])
    c.commit()
    c.close()
    b = bower_connector.connector({})
    assert (b.get("d1")["when"], b.get("d1")["updated"], b.get("d2")["when"]) == ("2030-01-01", "2031-02-01", "2031-02-02")


def test_a_misspelt_option_is_refused(home):
    with pytest.raises(ValueError, match="exclude_folder"):
        bower_connector.connector({"exclude_folder": ["Taxes"]})
    with pytest.raises(ValueError):
        bower_connector.connector({"exclude_files": [7]})
    with pytest.raises(FileNotFoundError):
        bower_connector.connector({"index": "/nowhere/index.db"}).health()


def test_a_sheet_says_what_its_columns_are(home):
    rows = ["Glaze book,,,", "", "Date,Glaze,Grams,Remark"] + ["2031-01-%02d,Celadon %d,%d,\"a, b\n\nc\"" % (n % 28 + 1, n, n * 3) for n in range(1000)]
    text = "\n".join(rows)
    c = sqlite3.connect(home / "drive_content.db")
    c.execute("INSERT INTO document_content VALUES('d4',?,?,'ok','2031-03-01')", (text, len(text)))
    c.commit()
    c.close()
    b = bower_connector.connector({})
    got = b.get("d4")["text"]
    head, first, *blocks = got.split("\n\n")
    assert first.startswith("Glaze book,,,\nDate,Glaze,Grams,Remark\n2031-01-01,Celadon 0,0,")
    assert len(blocks) > 30 and all(x.startswith("columns: Date,Glaze,Grams,Remark\n2031-") and len(x) <= 900 for x in blocks)
    assert got.count("Celadon") == 1000 and got.count("a, b") == 1000
    assert "columns: Date" in b.search("celadon 987")[0]["text"]
    same = bower_connector.with_columns
    assert same("Date,Grams\n1,2") == "Date,Grams\n1,2"        # a short one stays as it is
    numbers = "\n".join("%d,%d" % (n, n) for n in range(900))
    assert same(numbers) == numbers                             # and so does one that names no columns
    two = same("Sheet: Oxides\nName\tGrams\n" + "Cobalt\t4\n" * 200 + "\nSheet: Clays\nClay\tShrinks\n" + "Raku\t7\n" * 200)
    assert "columns: Name\tGrams\nCobalt" in two and "columns: Clay\tShrinks\nRaku" in two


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
        index = index_of(home / "index.db", {"w1": ("Roof quote.docx", "Word", "Home", STORY)})
        for options in ({}, {"index": index, "exclude_folders": ["Leases"]}):
            assert check(bower_connector.connector, {"db": str(home / "drive.db"), **options}) == []
    finally:
        sys.path.remove(repo)


# made-up questions, the document that has to come first, and words from the passage it is found by
QUESTIONS = [("where does the spare key hang", "d2", "blue enamel jug"),                  # the last sentence of 80,000 characters
             ("how much Celadon 5987 did I weigh", "d4", "columns: Date,Glaze,Grams"),     # row 988 of a sheet
             ("what does slate cost for the roof", "w1", "more than tin"),                # an Office file, from the index only
             ("when is the deposit returned", "d1", "thirty days")]


def test_questions_through_memory_search(home, tmp_path):
    repo = os.environ.get("CHRONICLE_REPO", "")
    if not os.path.isfile(os.path.join(repo, "chronicle_server", "memory.py")):
        pytest.skip("set CHRONICLE_REPO to a copy of the Chronicle repository to run this")
    sheet = "\n".join(["Date,Glaze,Grams"] + ["2031-01-%02d,Celadon %d,%d" % (n % 28 + 1, 5000 + n, n * 3) for n in range(1000)])
    index = index_of(home / "index.db", {"d2": ("Kiln notes", "Google Doc", "", STORY + " The spare key hangs behind the blue enamel jug."),
                                         "d4": ("Shared budget", "Google Sheet", "B/A", sheet),
                                         "w1": ("Roof quote.docx", "Word", "Home", "Slate costs more than tin."),
                                         "w2": ("Spare key.docx", "Word", "Bookcase", "The spare key hangs in a novel.")})
    server = tmp_path / "server"
    server.mkdir()
    passages = bower_connector.connector({}).describe()["suggest"]["passages"]
    (server / "config.json").write_text(json.dumps({"engine": {"embeddings": {"model": "hashing"}}, "sources": [
        {"name": "drive", "connector": str(HERE / "bower_connector.py"), "options": {"db": str(home / "drive.db"), "index": index}, "passages": passages}]}))
    sys.path.insert(0, repo)
    try:
        from chronicle_server.memory import Memory
        from chronicle_server.settings import Settings
        m = Memory(Settings.load(server))
        try:
            report = m.refresh()
            assert report["problems"] == [] and report["sources"]["drive"]["records"] == 4
            for ask, first, shows in QUESTIONS:
                got = m.recall.search(ask, 5, ["drive"], [])["results"]
                assert got and got[0]["id"] == first and shows in got[0]["text"], ask
            assert m.refresh()["sources"]["drive"]["changed"] == 0
        finally:
            m.close()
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


def test_a_long_document_in_parts(home, monkeypatch):
    pytest.importorskip("mcp")
    import bower_mcp
    number = "9044 1726 3358"
    text = "kiln " * 3999 + number + " and more. " * 2000      # the 20,000th character is in the number
    monkeypatch.setattr(bower_connector.Bower, "get", lambda self, id: {"id": id, "type": "document", "title": "Long", "text": text})
    app, parts, start = bower_mcp.server({"db": str(home / "drive.db")}), [], 0
    while start is not None:
        r = asyncio.run(app.call_tool("drive_read", {"id": "d1", "start": start}))
        r = r[1] if isinstance(r, tuple) else json.loads(r[0].text)
        parts, start = parts + [r["text"]], r.get("next")
    assert "".join(parts) == text and len(parts) == 3 and parts[1].startswith(number)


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
