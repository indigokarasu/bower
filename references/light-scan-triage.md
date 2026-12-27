# Light Scan Triage — turning arrivals into a disorganization report

`bower.scan.light` writes `light_scan_latest.json` but its `owned_files` /
`shared_files` arrays record only each item's **parent folder ID** (first element
of `parents`), not the folder name. To produce a human-readable "what arrived and
where" report (the deliverable for a cron-driven light scan), you must resolve
those parent IDs to names and group the arrivals.

This is a read-only, post-scan step. It makes no changes — `bower.apply` is the
only writer.

## Auth
Use the only known-good path (see `references/cron-drive-fallback.md`):
```python
import sys
sys.path.insert(0, "<profile>/scripts")
from google_auth import get_service
svc = get_service("drive", "v3",
                  ["https://www.googleapis.com/auth/drive"],
                  account="<user-google-email>")
```

## Triage recipe
1. Load `light_scan_latest.json`; note `query_since` (the cutoff) and the
   `owned_count` / `shared_count` split.
2. Collect distinct parent IDs from `owned_files[*].parents[0]` (and shared, if
   surfacing them).
3. `svc.files().get(fileId=pid, fields="id,name,mimeType").execute()` for each.
4. Group arrivals by resolved parent name; count; list contents.
5. Flag disorganization signals:
   - **timestamp-named folder piles** (`2031-01-05_12-00-01` style) — likely
     auto-generated export/checkpoint trees needing a dated-archive convention.
   - **scatter** — files of one project lying loose while a folder for that
     project exists. The script doesn't look for this; read the list.
   - **naming inconsistency** — one top-level folder named on another principle
     than the rest. Also yours to spot.

Shared arrivals are correctly excluded from action; just name the owner so the
cron report can say "N shared, non-actionable (owner: x)".

## PITFALL — Drive IDs are 33 chars; never truncate them
A Google Drive file/folder ID looks like
`1AbCdEfGhIjKlMnOpQrStUvWxYz012345` (33 chars). If you print/echo/copy an ID
and it gets **truncated to 24** (a common terminal/display wrap), a later
`get()` returns `HttpError 404 File not found`. The file is fine — your truncated
ID is wrong. Always copy the full 33-char ID verbatim.

## What a light scan does NOT do
- It never writes proposals. `bower.analyze` (run on the Sunday deep scan, or on
  request) converts arrivals into ranked, reviewable proposals.
- Detection-only. Nothing is applied unless the user has turned on automatic
  approval and the pattern is promoted.
- Owned arrivals can legitimately be **zero** between runs. Zero is not a
  failure — it means no new owned content arrived.
