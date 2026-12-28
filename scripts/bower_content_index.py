#!/usr/bin/env python3
"""Extract full document CONTENT from Drive so Chronicle can embed what files SAY.

Until now Drive reached Chronicle as metadata only -- filename, kind, folder,
owner, dates. That answers "find the file called X" and cannot answer "which
document said the deposit is refundable". Matches on a folder name can make the
recall look better than it is, because nothing has read the file.

PRIORITY ORDER: native Google formats first, then uploaded files.
That is also the right order on the merits --

  native               `files.export` returns clean text. No download of a
                       binary, no OCR, no parsing library. Docs -> text/plain,
                       Sheets -> text/csv, Slides -> text/plain.
  uploaded (PDF)       must be downloaded and parsed, often gigabytes in total,
                       and some are scans with no text layer at all.
                       Bounded per run and resumable for exactly that reason.

CONTENT LIVES IN ITS OWN DATABASE, deliberately. `drive.db` is rebuilt from
scratch every night by drive_to_sqlite.py (tmp file + atomic rename), so a
content column there would be destroyed daily and every PDF read again. `drive_content.db` survives; drive_to_sqlite.py joins it in.

OCR IS A SEPARATE, LATER PASS over rows the text pass already marked
`scanned` (no text layer). It is not folded into the text pass because it is
an order of magnitude slower per page (render + recognize vs. a library call)
and only worth paying once pdftotext has already proven there is nothing to
read. A vision LLM was considered and rejected for this: these are typed
documents run through a scanner, not photos, and a local OCR engine (already
installed, no network call, no per-page cost) reads them fine.

  python bower_content_index.py [--native] [--uploaded] [--ocr] [--limit N]
                                 [--budget S] [--dry-run] [--self-test]
"""
import sys

# --- --help guard -----------------------------------------------------------
# MUST sit before every import and side effect below: an unparsed `--help` used to fall through main() into a
# LIVE Drive extraction pass -- the single worst outcome for a help probe.
_HELP = """bower_content_index.py -- extract document CONTENT from Google Drive.

Drive reaches Chronicle as metadata only (name, kind, folder, owner, dates),
which cannot answer "which document said the deposit is refundable". This
script extracts what files actually SAY, into a separate long-lived database
(drive.db is rebuilt nightly and would destroy a content column).

Usage:
  python bower_content_index.py [--native] [--uploaded] [--ocr] [--limit N]
                                [--budget S] [--dry-run] [--self-test]
  python bower_content_index.py --help

Pass modes (at least one; --native is the default when none is given):
  --native       Export Google Docs/Sheets/Slides to text. Fast, no download,
                 no OCR. This is the default pass.
  --uploaded     Download and parse uploaded PDFs. Slower and bandwidth-bound;
                 bounded per run by --budget/--limit so it stays resumable.
  --ocr          OCR the scanned PDFs the text pass already marked `scanned`
                 (no text layer). Renders pages with pdftoppm, reads them with
                 tesseract. An order of magnitude slower per page than the text
                 pass, which is why it is a separate, later pass.

Options:
  --limit N        Cap candidates processed this run.
  --budget S       Wall-clock seconds for this run (default 1800, or the
                   BOWER_CONTENT_BUDGET env var). Both --limit and --budget
                   exist so a run can be cut short and RESUMED: candidates are
                   left in status 'scanned' and picked up next time.
  --dry-run        Print the first 3 candidates, touch no network, write no
                   state. Always safe to run.
  --self-test      Report presence of tesseract/pdftoppm/pdftotext. Always
                   exits 0 -- a missing tool is a fact to report, not a reason
                   to fail a run.
  -h, --help       Show this help and exit 0. Never touches Google Drive.

Each pass reads new files first. Then it reads again, until the budget is used up,
the files whose text was cut at a lower limit than today's and the files that
changed in Drive after they were read. The text a file has stays until the new
one is there.

Environment:
  BOWER_HOME             One folder for all of Bower's files (see bower_paths.py).
  BOWER_CONTENT_BUDGET   Default --budget in seconds (default 1800).
  BOWER_MAX_CHARS        How much of one file's text to keep (default 250000
                         characters, about 100 pages).

Exit codes:
  0  success (including --dry-run and --self-test)
  1  one or more documents failed; see the per-document status in
     drive_content.db (status column: ok / uploaded / ocr / ocr_empty /
     failed:<reason>)
  2  bad usage (unknown or missing argument)

Prerequisites: a way into Drive (see bower_google.py), pdftotext, plus
tesseract + pdftoppm from poppler for --ocr only. The pure-python candidate
selection and page-joining logic is covered by test_bower_content_index.py.
"""
if __name__ == "__main__" and ("-h" in sys.argv or "--help" in sys.argv):
    print(_HELP)
    sys.exit(0)

import argparse
import glob
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bower_paths  # noqa: E402
from bower_google import get_service  # noqa: E402

DRIVE_DB = bower_paths.drive_db()
CONTENT_DB = bower_paths.content_db()
SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]

# Native Google formats and the text type each exports cleanly to.
NATIVE = {
    "Google Doc": "text/plain",
    "Google Sheet": "text/csv",
    "Google Slides": "text/plain",
    "Drawing": None,       # vector image; no text to export
    "Form": None,          # structure, not prose
}
MAX_BYTES = 25 * 1024 * 1024     # skip absurd files rather than stall a run
MAX_CHARS = int(os.environ.get("BOWER_MAX_CHARS") or 250000)   # of one file
ONCE = 40000                     # the limit before BOWER_MAX_CHARS: a text of just this length was cut there
OCR_MAX_PAGES = 15               # tesseract cost is linear in pages; this bounds
                                  # worst-case run time on multi-hundred-page scans
STEAL_PROBE_INTERVAL = 60.0      # seconds between hypervisor-throttle checks;
                                  # vmstat itself samples for ~9s, so probing every
                                  # document would waste as much time as the OCR


def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS document_content (
        file_id TEXT PRIMARY KEY,
        content TEXT,
        chars INTEGER,
        status TEXT,
        extracted_at TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_dc_status ON document_content(status)")
    # files that were longer than the limit, and that limit: a higher one reads them again
    db.execute("CREATE TABLE IF NOT EXISTS cut (file_id TEXT PRIMARY KEY, at INTEGER)")
    db.commit()


def tidy(t):
    if not t:
        return ""
    t = t.replace("\x00", "")
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def had(dst, fid):
    """Does this file have a text already?"""
    r = dst.execute("SELECT length(content) FROM document_content WHERE file_id=?", (fid,)).fetchone()
    return bool(r and r[0])


def save(dst, fid, text, status, now, final=False):
    """Keep what a file said, up to MAX_CHARS, and note whether there was more.

    A file that had a text keeps it when this reading gave none. A scan is marked for the OCR pass again, a
    file that is too large (or any, in the OCR pass: `final`) is left alone until it changes, and after any
    other failure the next run tries again.
    """
    if not text and status != "empty" and had(dst, fid):
        if status == "scanned":
            dst.execute("UPDATE document_content SET status='scanned', extracted_at=? WHERE file_id=?", (now, fid))
        elif final or status == "toolarge":
            dst.execute("INSERT OR REPLACE INTO cut SELECT file_id, ? FROM document_content "
                        "WHERE file_id=? AND (chars=? OR file_id IN (SELECT file_id FROM cut))", (MAX_CHARS, fid, ONCE))
            dst.execute("UPDATE document_content SET extracted_at=?, status=CASE status WHEN 'scanned' THEN 'ocr' ELSE status END "
                        "WHERE file_id=?", (now, fid))
        return
    longer = len(text) > MAX_CHARS
    if longer:                                        # the cut doesn't go through a number
        text = text[:MAX_CHARS]
        text = text[:-200] + re.sub(r"\d[\d\W_]{0,60}\Z", "", text[-200:])
    dst.execute("INSERT OR REPLACE INTO document_content"
                "(file_id, content, chars, status, extracted_at) VALUES(?,?,?,?,?)",
                (fid, text, len(text), status, now))
    dst.execute("DELETE FROM cut WHERE file_id=?", (fid,))
    if longer:
        dst.execute("INSERT INTO cut VALUES(?,?)", (fid, MAX_CHARS))


def export_native(svc, file_id, mime_out):
    data = svc.files().export(fileId=file_id, mimeType=mime_out).execute()
    if isinstance(data, bytes):
        return data.decode("utf-8", "ignore")
    return str(data)


def download(svc, file_id):
    return svc.files().get_media(fileId=file_id).execute()


def pdf_to_text(blob):
    """pdftotext (poppler) rather than a Python PDF library.

    It is already installed, it is C and therefore cheap on a box with a
    history of CPU throttling, and `-layout` keeps tables readable. A pure
    Python parser would be slower and hold the whole document in memory.
    A PDF with no text layer returns almost nothing -- that is a scan, and it
    is recorded as `scanned` rather than retried forever.
    """
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as fh:
        fh.write(blob)
        path = fh.name
    try:
        r = subprocess.run(["pdftotext", "-layout", "-q", path, "-"],
                           capture_output=True, timeout=120)
        return r.stdout.decode("utf-8", "ignore")
    finally:
        os.unlink(path)


def _page_num(png_path):
    """Sort key for pdftoppm's `<prefix>-<n>.png` output.

    poppler pads `<n>` to the width of the largest page number in the
    requested range, so a plain string sort would put page 10 before page 2.
    """
    m = re.search(r"-(\d+)\.png$", png_path)
    return int(m.group(1)) if m else 0


def render_pages(pdf_path, prefix, max_pages):
    """pdftoppm one PNG per page, capped at `max_pages`.

    `-png` is not optional: without it pdftoppm writes `<prefix>-<n>.ppm`, the
    glob below matches nothing, and every scanned document is filed as
    `ocr_empty` having never been read (the first live run did exactly that).
    `-gray` shrinks tesseract's input (color is wasted on a scanned page) and
    `-r 200` is a DPI floor tesseract reads reliably without the memory blowup
    of rendering at print resolution. A render failure (corrupt PDF, timeout)
    raises here and is caught by the caller as a document-level failure --
    there is nothing to OCR yet, unlike a single bad page after a good render.
    """
    subprocess.run(["pdftoppm", "-png", "-r", "200", "-gray", "-f", "1", "-l", str(max_pages),
                    pdf_path, prefix], capture_output=True, timeout=300, check=True)
    return sorted(glob.glob(prefix + "-*.png"), key=_page_num)


def ocr_page(png_path, timeout=120):
    """Run tesseract on one already-rendered page.

    Caught here, not by the caller: a single corrupt or unreadable page must
    mark only that page, not fail a document most of whose pages are fine.
    """
    try:
        r = subprocess.run(["tesseract", png_path, "-", "-l", "eng", "--psm", "3"],
                           capture_output=True, timeout=timeout)
        if r.returncode != 0:
            return ""
        return r.stdout.decode("utf-8", "ignore")
    except Exception:                                    # noqa: BLE001
        return ""


def pdf_to_text_ocr(svc, file_id, max_pages):
    """OCR a PDF pdftotext already proved has no text layer.

    Re-downloads the file: the text pass discards the blob once it has its
    verdict (`scanned`), so nothing is cached to render from. `download()` is
    the same Drive call the uploaded-PDF path already makes; the OCR itself
    (pdftoppm + tesseract) is local, no network.
    """
    blob = download(svc, file_id)
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as fh:
        fh.write(blob)
        pdf_path = fh.name
    tmpdir = tempfile.mkdtemp(prefix="bower_ocr_")
    try:
        pages = render_pages(pdf_path, os.path.join(tmpdir, "page"), max_pages)
        texts = [ocr_page(p) for p in pages]
        return "\n\n".join(t for t in texts if t)
    finally:
        os.unlink(pdf_path)
        shutil.rmtree(tmpdir, ignore_errors=True)


def steal_now():
    """Mean of three vmstat samples, discarding vmstat's own first line (a
    boot-time average, not a live one) -- same sampling as
    ops/embed_backlog.sh's steal_now(), because a single live sample is noisy
    (an hourly backup spike reads the same as a sustained hypervisor cap).
    Returns None, not 0, when vmstat is unavailable or unparseable, so a probe
    failure skips pacing instead of being mistaken for a calm box.
    """
    try:
        r = subprocess.run(["vmstat", "3", "4"], capture_output=True, timeout=15)
        lines = [ln for ln in r.stdout.decode("utf-8", "ignore").splitlines() if ln.strip()]
        samples = lines[-3:]
        vals = [float(ln.split()[-2]) for ln in samples]
        return sum(vals) / len(vals) if vals else None
    except Exception:                                    # noqa: BLE001
        return None


def steal_pace(steal):
    """Seconds to sleep between OCR documents at a given steal%.

    Same tiers and pace values as ops/embed_backlog.sh's WORKERS/PACE_MS
    ladder (this loop is single-document, so only the pace half applies).
    High steal means slower, never stopped: a hard stop-gate blocked an
    earlier backlog permanently because this box idles at 35-90% steal from
    host-side pressure even when its own CPU use is near zero.
    """
    if steal is None:
        return 0.0
    if steal >= 75:
        return 30.0   # crawl
    if steal >= 50:
        return 12.0   # slow
    if steal >= 25:
        return 4.0    # gentle
    if steal >= 10:
        return 1.0    # normal
    return 0.25        # turbo


def allowed_ids():
    """The listed files outside the excluded folders, or None when no folder is excluded."""
    names = bower_paths.excluded_folders()
    if not names:
        return None
    src = sqlite3.connect("file:%s?mode=ro" % DRIVE_DB, uri=True)
    rows = src.execute("SELECT file_id, folder FROM documents").fetchall()
    src.close()
    return {fid for fid, folder in rows if not bower_paths.left_out(folder, names)}


def pending(dst, kinds, limit):
    """Files of these kinds that have no content row yet.

    `have` is every file_id already in document_content REGARDLESS of status
    (ok/empty/scanned/failed/toolarge/unsupported) -- a file that was already
    tried, however it came out, is not tried again by this pass. That is what
    makes --uploaded resumable across a budget cutoff.
    """
    src = sqlite3.connect("file:%s?mode=ro" % DRIVE_DB, uri=True)
    src.row_factory = sqlite3.Row
    have = {r[0] for r in dst.execute("SELECT file_id FROM document_content")}
    qmarks = ",".join("?" * len(kinds))
    rows = src.execute(
        "SELECT file_id, name, kind FROM documents WHERE kind IN (%s)" % qmarks,
        list(kinds)).fetchall()
    src.close()
    may = allowed_ids()
    out = [r for r in rows if r["file_id"] not in have and (may is None or r["file_id"] in may)]
    return out[:limit] if limit else out


def was_cut(dst):
    """Files cut at a lower limit than today's, whichever version of Bower cut them."""
    ensure(dst)
    return {r[0] for r in dst.execute(
        "SELECT d.file_id FROM document_content d LEFT JOIN cut c ON c.file_id = d.file_id "
        "WHERE coalesce(c.at, CASE WHEN d.chars = ? THEN d.chars END) < ?", (ONCE, MAX_CHARS))}


def again(dst, kinds, limit):
    """Files to read a second time: first those that were cut, then those that changed after they were read.

    A list from before `modified_at` can't say what changed. drive.db has only the day of a change, so a file
    that was read on that same day is read once more. Scans that were cut are the OCR pass's.
    """
    src = sqlite3.connect("file:%s?mode=ro" % DRIVE_DB, uri=True)
    src.row_factory = sqlite3.Row
    dated = "modified_at" in {r[1] for r in src.execute("PRAGMA table_info(documents)")}
    rows = src.execute("SELECT file_id, name, kind, %s AS day FROM documents WHERE kind IN (%s)"
                       % ("modified_at" if dated else "''", ",".join("?" * len(kinds))), list(kinds)).fetchall()
    src.close()
    short, may = was_cut(dst), allowed_ids()
    read = {r[0]: (r[1] or "", r[2] or "")
            for r in dst.execute("SELECT file_id, extracted_at, status FROM document_content")}
    cut, changed = [], []
    for r in rows:
        fid = r["file_id"]
        if fid not in read or (may is not None and fid not in may):
            continue
        at, status = read[fid]
        if at and (r["day"] or "")[:10] >= at[:10]:
            changed.append(r)
        elif fid in short and status != "ocr":
            cut.append(r)
    out = cut + changed
    return out[:limit] if limit is not None else out


def ocr_pending(dst, limit):
    """Rows the text pass marked `scanned`: no text layer, never OCR'd, or
    changed since. After them, scans whose text was cut at a lower limit.

    Re-running --ocr after a budget cutoff resumes for free: a row's status
    flips to `ocr`/`ocr_empty`/`failed:...` as soon as it is processed, so it
    no longer matches this query. Returns plain file_id strings, not Row
    objects: unlike `pending()`'s DRIVE_DB read, CONTENT_DB connections in
    this file never set row_factory.
    """
    rows = [r[0] for r in dst.execute(
        "SELECT file_id FROM document_content WHERE status='scanned' ORDER BY file_id")]
    short = was_cut(dst)
    rows += [r[0] for r in dst.execute(
        "SELECT file_id FROM document_content WHERE status='ocr' ORDER BY file_id") if r[0] in short]
    may = allowed_ids()
    rows = rows if may is None else [r for r in rows if r in may]
    return rows[:limit] if limit else rows


def run(phase, kinds, limit, budget, dry_run=False):
    dst = sqlite3.connect(CONTENT_DB, timeout=60)
    ensure(dst)
    todo = pending(dst, kinds, limit)
    new = len(todo)
    todo += again(dst, kinds, limit - new if limit else None)
    print("== %s: %d files pending, %d to read again" % (phase, new, len(todo) - new))
    if dry_run:
        for r in todo[:3]:
            print("  candidate: %s  %s" % (r["file_id"], r["name"]))
        dst.close()
        return 0
    if not todo:
        dst.close()
        return 0

    svc = get_service("drive", "v3", SCOPES)
    t0 = time.time()
    done = empty = failed = scanned = 0
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    for i, r in enumerate(todo, 1):
        if time.time() - t0 > budget:
            print("  [budget] stopping at %d/%d; the rest resumes next run" % (i, len(todo)))
            break
        fid, kind = r["file_id"], r["kind"]
        status, text = "ok", ""
        try:
            if kind in NATIVE and NATIVE[kind]:
                text = export_native(svc, fid, NATIVE[kind])
            elif kind == "PDF":
                blob = download(svc, fid)
                if len(blob) > MAX_BYTES:
                    status = "toolarge"
                else:
                    text = pdf_to_text(blob)
                    # A PDF that yields almost nothing has no text layer.
                    if len(re.sub(r"\s", "", text or "")) < 40:
                        status, text = "scanned", ""
            else:
                status = "unsupported"
        except Exception as exc:                       # noqa: BLE001
            status = "failed:%s" % type(exc).__name__
        text = tidy(text)
        if status == "ok" and not text:
            status = "empty"
        save(dst, fid, text, status, now)
        if status == "ok":
            done += 1
        elif status == "scanned":
            scanned += 1
        elif status == "empty":
            empty += 1
        else:
            failed += 1
        if i % 50 == 0:
            dst.commit()
            print("  %d/%d  ok=%d scanned=%d empty=%d failed=%d  (%.0fs)"
                  % (i, len(todo), done, scanned, empty, failed, time.time() - t0), flush=True)
    dst.commit()

    tot = dst.execute("SELECT COUNT(*) FROM document_content").fetchone()[0]
    chars = dst.execute("SELECT COALESCE(SUM(chars),0) FROM document_content").fetchone()[0]
    print("  extracted %d (scanned %d, empty %d, failed %d) in %.0fs"
          % (done, scanned, empty, failed, time.time() - t0))
    print("  content rows: %d, %.1f MB of text" % (tot, chars / 1e6))
    dst.close()
    return 0


def run_ocr(limit, budget, max_pages=OCR_MAX_PAGES, dry_run=False):
    dst = sqlite3.connect(CONTENT_DB, timeout=60)
    ensure(dst)
    todo = ocr_pending(dst, limit)
    print("== ocr: %d scanned files pending" % len(todo))
    if dry_run:
        for fid in todo[:3]:
            print("  candidate: %s" % fid)
        dst.close()
        return 0
    if not todo:
        dst.close()
        return 0

    svc = get_service("drive", "v3", SCOPES)
    t0 = time.time()
    done = empty = failed = 0
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    last_probe = 0.0
    pace = 0.0
    for i, fid in enumerate(todo, 1):
        if time.time() - t0 > budget:
            print("  [budget] stopping at %d/%d; the rest resumes next run" % (i, len(todo)))
            break
        now_t = time.time()
        if now_t - last_probe >= STEAL_PROBE_INTERVAL:
            st = steal_now()
            pace = steal_pace(st)
            last_probe = now_t
            if st is not None:
                print("  steal=%.0f%% pace=%.1fs" % (st, pace))
        status, text = "ocr", ""
        try:
            text = pdf_to_text_ocr(svc, fid, max_pages)
        except Exception as exc:                       # noqa: BLE001
            status, text = "failed:%s" % type(exc).__name__, ""
        text = tidy(text)
        if status == "ocr" and len(re.sub(r"\s", "", text or "")) < 40:
            status, text = "ocr_empty", ""
        save(dst, fid, text, status, now, final=True)
        if status == "ocr":
            done += 1
        elif status == "ocr_empty":
            empty += 1
        else:
            failed += 1
        if i % 20 == 0:
            dst.commit()
            print("  %d/%d  ocr=%d ocr_empty=%d failed=%d  (%.0fs)"
                  % (i, len(todo), done, empty, failed, time.time() - t0), flush=True)
        if pace:
            time.sleep(pace)
    dst.commit()

    print("  ocr'd %d (empty %d, failed %d) in %.0fs"
          % (done, empty, failed, time.time() - t0))
    dst.close()
    return 0


def run_self_test():
    """Report whether the OCR toolchain is on PATH and always exit 0.

    This box may not have tesseract/pdftoppm installed yet; that is a fact to
    report, not a reason to fail a build or a dry pass that never calls them.
    """
    for name in ("tesseract", "pdftoppm", "pdftotext"):
        path = shutil.which(name)
        print("%s: %s" % (name, path or "NOT FOUND"))
    return 0


def main(argv):
    # `argv` is the argument list ONLY (no program name) — the `__main__`
    # block passes sys.argv[1:]. Tests call main(["--dry-run"]) directly, so
    # this must not slice argv again. Real argument validation: an unknown flag
    # used to be silently ignored and the run proceeded anyway, so a typo'd
    # invocation still hit the Drive API and still wrote state. Bad usage is
    # now exit 2, before any network use.
    ap = argparse.ArgumentParser(
        prog="bower_content_index.py", add_help=False,
        description="Extract document content from Google Drive into "
                    "drive_content.db.",
        epilog="Run with --help for the full option reference.")
    ap.add_argument("--native", action="store_true",
                    help="export Google Docs/Sheets/Slides (default pass)")
    ap.add_argument("--uploaded", action="store_true",
                    help="download and parse uploaded PDFs")
    ap.add_argument("--ocr", action="store_true",
                    help="OCR scanned PDFs left in status 'scanned'")
    ap.add_argument("--limit", type=int, default=None, metavar="N",
                    help="cap candidates processed this run")
    ap.add_argument("--budget", type=float, default=None, metavar="S",
                    help="wall-clock seconds for this run "
                         "(default 1800 / BOWER_CONTENT_BUDGET)")
    ap.add_argument("--dry-run", action="store_true",
                    help="print 3 candidates, no network, no writes")
    ap.add_argument("--self-test", action="store_true",
                    help="report tesseract/pdftoppm/pdftotext presence")
    args, unknown = ap.parse_known_args(argv)
    if unknown:
        ap.error("unrecognized arguments: %s" % " ".join(unknown))

    limit = args.limit
    budget = args.budget
    if budget is None:
        budget = float(os.environ.get("BOWER_CONTENT_BUDGET", "1800"))

    if args.self_test:
        return run_self_test()

    dry_run = args.dry_run
    want_uploaded = args.uploaded
    want_ocr = args.ocr
    want_native = args.native or not (want_uploaded or want_ocr)

    rc = 0
    if want_native:
        rc |= run("native (Docs/Sheets/Slides)",
                  [k for k, v in NATIVE.items() if v], limit, budget, dry_run)
    if want_uploaded:
        rc |= run("uploaded (PDF)", ["PDF"], limit, budget, dry_run)
    if want_ocr:
        rc |= run_ocr(limit, budget, OCR_MAX_PAGES, dry_run)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
