#!/usr/bin/env python3
"""Bower light-scan triage — read-only.

Resolves parent folder IDs in light_scan_latest.json to names, groups the
owned arrivals by location, flags piles of timestamp-named folders, and lists
shared files.

Read-only: makes no changes. Companion to references/light-scan-triage.md.

Usage:
    python3 scripts/bower_light_triage.py [options]

Options:
    -h, --help        Show this help message and exit.
    --data DIR        ocas-bower data dir (default:
                     see bower_paths.py).
    --account EMAIL  Google account to authenticate as
                     (default: $OCAS_OPERATOR_EMAIL, else the sign-in's own account).
    --json            Emit structured JSON on stdout instead of the
                     human-readable report.

Requires an interpreter with googleapiclient + requests available; if
`import googleapiclient, requests` fails the script explains why (see
references/cron-drive-fallback.md -> "Operational pitfalls").
"""
import argparse
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bower_paths  # noqa: E402

DEFAULT_DATA = str(bower_paths.data_dir())
DEFAULT_OWNER = os.environ.get("OCAS_OPERATOR_EMAIL") or None

# Timestamp-named export/checkpoint folders are exactly YYYY-MM-DD_HH-MM-SS.
# (Avoid naive [:4].isdigit() — it false-positives on names like
#  "1234 Example Avenue 5".)
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$")


def build_parser():
    p = argparse.ArgumentParser(
        prog="bower_light_triage.py",
        description="Read-only light-scan triage: resolve parent IDs to names, "
                    "group owned arrivals, flag disorganization signals, list shared files.",
    )
    p.add_argument("--data", default=DEFAULT_DATA,
                   help=f"ocas-bower data dir (default: {DEFAULT_DATA})")
    p.add_argument("--account", default=DEFAULT_OWNER,
                   help=f"Google account to authenticate as (default: {DEFAULT_OWNER})")
    p.add_argument("--json", action="store_true",
                   help="Emit structured JSON on stdout instead of the human-readable report")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    data = Path(args.data)

    scan_path = data / "light_scan_latest.json"
    if not scan_path.exists():
        sys.stderr.write(
            f"ERROR: light_scan_latest.json not found at {scan_path}\n"
            f"  Expected a bower.scan.light run to have written this file first.\n"
            f"  Run 'bower.scan.light' (or the light-scan cron job), then retry.\n")
        return 2

    # Lazy import: Drive dependencies (googleapiclient, requests) must not block
    # --help. Importing at module top would force a failed import before argparse
    # can print usage on hosts where those packages are missing.
    from bower_google import get_service
    try:
        import googleapiclient  # noqa: F401
    except ImportError as e:
        sys.stderr.write(
            f"ERROR: could not import Google's client library ({e}).\n"
            f"  Use an interpreter with BOTH googleapiclient and requests available, e.g.\n"
            f"  /usr/bin/python3  (verify: python3 -c 'import googleapiclient, requests').\n"
            f"  See references/cron-drive-fallback.md -> 'Operational pitfalls'.\n")
        return 3

    try:
        svc = get_service("drive", "v3", ["https://www.googleapis.com/auth/drive"],
                          account=args.account)
        scan = json.loads(scan_path.read_text())
    except Exception as e:
        sys.stderr.write(f"ERROR: failed to load scan data or authenticate: {e}\n")
        return 4

    owned = scan.get("owned_files", [])
    shared = scan.get("shared_files", [])

    # resolve distinct parent ids (first parent)
    parents = {}
    for f in owned:
        for p in (f.get("parents") or []):
            parents.setdefault(p, None)
    for pid in list(parents.keys()):
        try:
            r = svc.files().get(fileId=pid, fields="id,name,mimeType").execute()
            parents[pid] = r.get("name", "?")
        except Exception as e:
            parents[pid] = f"<unresolved:{str(e)[:40]}>"

    groups = defaultdict(list)
    for f in owned:
        pid = (f.get("parents") or ["?"])[0]
        groups[parents.get(pid, pid)].append(f)

    ts_folders = [it for it in owned
                  if it["mimeType"] == "application/vnd.google-apps.folder"
                  and TS_RE.match(it["name"])]

    if args.json:
        out = {
            "owned_by_location": {
                loc: [{"name": it["name"],
                       "kind": "FOLDER" if it["mimeType"] == "application/vnd.google-apps.folder" else "file"}
                      for it in items]
                for loc, items in sorted(groups.items(), key=lambda kv: -len(kv[1]))
            },
            "disorganization_signals": {
                "timestamp_named_folder_piles": (
                    {"count": len(ts_folders),
                     "location": parents.get((ts_folders[0].get("parents") or ["?"])[0], "?"),
                     "names": [it["name"] for it in ts_folders]}
                    if ts_folders else None),
            },
            "shared": [{"name": s["name"], "owners": s.get("owners")} for s in shared],
            "summary": {
                "owned": len(owned),
                "owned_folders": sum(1 for i in owned
                                     if i["mimeType"] == "application/vnd.google-apps.folder"),
                "shared": len(shared),
            },
        }
        print(json.dumps(out, indent=2))
        return 0

    # ── Human-readable report (default) ──
    print("=== OWNED ARRIVALS BY LOCATION ===")
    for loc, items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        print(f"\n[{loc}] ({len(items)} items)")
        for it in items:
            kind = "FOLDER" if it["mimeType"] == "application/vnd.google-apps.folder" else "file"
            print(f"   - {it['name']}  ({kind})")

    if ts_folders:
        pid = (ts_folders[0].get("parents") or ["?"])[0]
        print(f"\n=== DISORGANIZATION SIGNALS ===")
        print(f"  * TIMESTAMP-NAMED FOLDER PILE: {len(ts_folders)} folders "
              f"('YYYY-MM-DD_HH-MM-SS') under [{parents.get(pid, pid)}]")
        for it in ts_folders:
            print(f"      {it['name']}")

    print(f"\n=== SHARED (non-actionable) ===")
    for s in shared:
        print(f"   - {s['name']}  owner={s.get('owners', 'unknown')}")

    n_folders = sum(1 for i in owned if i["mimeType"] == "application/vnd.google-apps.folder")
    print(f"\nSUMMARY: {len(owned)} owned ({n_folders} folders), {len(shared)} shared.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
