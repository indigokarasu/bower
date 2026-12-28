---
name: ocas-bower
license: MIT
source: https://github.com/indigokarasu/bower
description: >-
  NOT for routine Drive work. Google Drive organizer - load ONLY when the
  user explicitly asks to organize, clean up, restructure, or audit their
  Google Drive, reports it as disorganized, or asks to apply pending Bower
  proposals, or for a scheduled Bower scan that the user set up. Reads the
  names and text of files, keeps a searchable copy on this computer, proposes
  moves and renames, applies them once approved, and can fill in empty file
  descriptions with a language model. Needs a Google sign-in for Drive.

includes:
- references/**
- scripts/**
metadata:
  author: Indigo Karasu (indigokarasu)
  version: "1.7.0"
  hermes:
    category: utilities
    tags:
    - google-drive
    - file-organization
    - auto-organize
    - ocas-core
    config:
    - key: OCAS_OPERATOR_EMAIL
      description: "Google account whose Drive Bower scans, and the key used to resolve
        shared-file owners in light-scan triage"
      default: "operator@example.com"
    - key: BOWER_CONTENT_BUDGET
      description: "Default wall-clock seconds for one bower_content_index.py pass
        before it stops early and leaves the rest resumable"
      default: "1800"
    - key: HERMES_HOME
      description: "Agent root used to locate commons/data/ocas-bower artifacts and
        the google_auth module; falls back to ~/.hermes"
      default: "~/.hermes"
    - key: BOWER_HOME
      description: "One folder for everything Bower keeps, for agents other than
        Hermes; see references/any-agent.md"
      default: ""
    - key: BOWER_EXCLUDE_FOLDERS
      description: "Comma-separated folder names whose files are not listed, read or
        found, with all they hold"
      default: ""
    - key: BOWER_MAX_CHARS
      description: "How many characters to keep of one file's text; files cut at a
        lower limit are read again by the next runs"
      default: "250000"
    - key: BOWER_GOOGLE_CREDENTIALS
      description: "A Google sign-in file, when there is no Hermes sign-in helper"
      default: ""
triggers:
- google drive
- drive organizer
- file organization
- drive cleanup
- auto-organize
---

## Interactive Menu

When the user starts Bower without saying what they want, present a two-level menu. See `references/interactive-menu.md` for the full menu structure.

## When to Use

- Google Drive cleanup and organization
- Duplicate file detection and merging
- Folder structure optimization
- Preference-based auto-organization rules
- Drive health monitoring and reporting

# Bower

Bower keeps Google Drive organized without ever deleting anything. It learns your organizational style from your existing structure, applies domain-native logic where it detects known domains, and builds a personalized preference profile. If you turn it on, it approves by itself the patterns you consistently accept. The goal: a Drive that looks the way you would have organized it yourself.

**Current status:** On a large Drive most folders are often one nested backup
tree, which is **out of Bower's scope**: Bower organizes, never deletes. Only the
curated root folders are in scope, so deep scans are **sampled**
(`scan_coverage: 0.5`): enumerate all folders once (cached), then sample 300 direct
children per curated root. For counts, pending proposals and detected domains, read
`commons/data/ocas-bower/drive_digest.json` and `proposals.jsonl`. Expect many
pending proposals to be title-keyword false positives (see Gotchas). On a Drive that
is already tidy, Bower's value is drift monitoring, health confirmation and executing
*reviewed* proposals, not bulk reorganization.

## Trigger conditions

- "Organize my Drive"
- "Clean up my Google Drive"
- "What's disorganized in my Drive?"
- "Show me what Bower found" / "Run a Drive scan"
- "Apply the pending Bower proposals"
- "What has Bower learned about my preferences?"
- "What would you do to this folder?" / "Simulate Bower on my Projects folder"
- "Turn on quiet mode" / "Run silently"
- Bower's background scan job fires, if the user set one up

## When NOT to Use

- Deleting files — Bower never deletes
- Managing sharing permissions — Bower doesn't touch permissions
- Creating top-level taxonomy from scratch — Bower infers from existing structure
- Interacting with non-Drive storage — Bower is Drive-only
- Applying domain logic to undetected domains — needs 5+ files or 2+ subfolders to activate
- Web research or document analysis — use Sift
- Chronicle ingestion

## What Bower reads, keeps and sends

- **Reads** the names, folders, sharing and text of the files in Drive, except the
  folders in `BOWER_EXCLUDE_FOLDERS`.
- **Keeps** a list of the files and their text on this computer (`drive.db`,
  `drive_content.db`), so that `bower_connector.py` and `bower_mcp.py` can search
  them.
- **Sends** to Google only what it takes to read and change Drive. Two steps send
  something elsewhere. `bower_describe.py` sends each file's name and the first
  4,000 characters of its text to the language model you set. `bower_analyze.py`
  sends folder names and up to 20 file names per folder to the service behind the
  `jeveer` skill, if that skill is installed.

Tell the user this before the first scan. Run `bower_describe.py` only when they
agree that the text of their files goes to that model.

## Responsibility boundary

Bower does: scan Drive structure and file contents, build a preference profile from evidence, detect and apply domain-specific organization logic, identify outliers, propose folder moves, renames, and description writes, auto-approve promoted patterns if the user has turned that on, apply approved changes using the system's Google Drive access, maintain a full audit trail.

Adjacent responsibility: Sift handles web research and document analysis. Bower emits a signal per file in its journal. Signals about people, places, events and themes, which Chronicle can read, are off until the user turns them on.

## Ontology types

The last four are used only when `emit_entity_signals` is on.

- **Thing/DigitalArtifact** — Drive files and folders that Bower scans, classifies, and organizes. Bower includes signals in journal payloads for all discovered Drive artifacts.
- **Entity/Person** — People referenced in documents, shared-with metadata, and collaborators encountered during scans.
- **Place** — Locations found in documents (travel documents, address lists, venue information).
- **Concept/Event** — Events, projects, or topics that documents are about (e.g., a folder of wedding planning docs, a project kickoff deck).
- **Concept/Idea** — Themes and topics reflected by folder structure and document content (e.g., recurring interest in machine learning across multiple folders).

## Signal emission

Bower includes a Thing/DigitalArtifact signal in the journal payload for each file it scans. The other four types say something about the user's life, so they are written only when `emit_entity_signals` is true in the config. Ask before you set it; it is false by default. The same goes for `bower_mem_ingest.py`: run it only when the user asks for facts from their documents to go to their memory. All signals carry `user_relevance: "user"`. One signal per unique artifact/entity, deduplicated by `file_id` (artifacts) or email (persons). Signals are written to the `signal` payload field during `bower.scan.deep` and `bower.scan.light`.

For full JSON schema examples, see `references/signal_examples.md`.

## Commands

| Command | Summary |
|---------|---------|
| `bower.scan.deep` | Full Drive crawl, folder-by-folder. `--founding` for first use. `--analyze-now` for early results. |
| `bower.scan.light` | Incremental scan of recent changes. Arrival detection; applies promoted patterns only if automatic approval is on. |
| `bower.analyze` | Domain logic + generic rules → ranked proposals. Read-only. |
| `bower.simulate` | Read-only scan of a folder. Shows what Bower would do. |
| `bower.proposals.review` | List pending proposals by folder, confidence, domain. |
| `bower.proposals.approve` | Approve a subset. Requires explicit scope. |
| `bower.proposals.reject` | Reject proposals. Suppresses patterns. |
| `bower.apply` | Execute approved proposals. `--dry-run` to preview. |
| `bower.undo` | Reverse moves, renames, description writes. |
| `bower.preferences.show` | Display preference profile. |
| `bower.preferences.lock` | Mark a preference field or pattern as fixed (prevents auto-inference from overwriting it). |
| `bower.preferences.quiet` | Toggle quiet mode (suppresses digest only). |
| `bower.feedback.clear` | Clear suppression patterns or demotions. |
| `bower.status` | SkillStatus summary. `--trend` for 8-week health. |
| `bower.init` | First-use initialization. |

Full flag descriptions and semantics: `references/command_reference.md`

## Workflow

The Bower organization pipeline: **scan → analyze → propose → apply → learn**.

1. Scan Drive structure and file contents
2. Analyze with domain-specific logic (taxes by year, projects by name, etc.)
3. Propose non-destructive moves/renames
4. Apply approved changes
5. Learn from accepted patterns

## Execution flow

### First use (founding run)
`bower.init` → `bower.scan.deep --founding` (Phase 1: tree discovery; Phase 2: scan folders one at a time, resume across sessions) → `bower.analyze` → present high-confidence proposals as batch → if accepted: `bower.apply`. Founding run batch approval grants immediate pattern promotion credit. Use `--analyze-now` for early results before all folders scanned.

Founding run checklist:

- [ ] Run `bower.init` first — it creates the data/journal dirs, and writes `config.json`. Ask whether the user wants scheduled scans, and register jobs only after a yes (check for existing jobs first to avoid duplicates)
- [ ] On a Drive with >10K items, do **not** attempt full enumeration; use the sampled strategy (`references/large-drive-scanning.md`)
- [ ] Let Phase 1 enumerate and cache all folders before Phase 2 starts sampling children
- [ ] Resume across sessions rather than restarting — `scan_progress.json` is the source of truth, and `bower_resume_scan.py` does this
- [ ] Run `bower.analyze` incrementally (`--analyze-now`) so proposals appear before the scan completes
- [ ] Present high-confidence proposals as a **batch** and get explicit approval before applying — founding batch approval grants immediate pattern promotion credit, so do not batch-approve reflexively
- [ ] Turn on automatic approval (`auto_approve_tiers`) only if the user asks for it, and not before at least one deep scan completes

### Steady state
For a user who agreed to scheduled scans. Daily light scan, for example at 02:00: `bower.scan.light` → arrival detection → apply promoted high-confidence matches if automatic approval is on. Weekly deep scan, for example Sunday at 01:00: run the **sampled** deep scan (`commons/data/ocas-bower/deep_scan_sampled.py` — NOT full enumeration) → `bower.analyze` (run `scripts/bower_analyze.py`, which reads the canonical data dir) → emit Drive health signal to Vesper. Silent unless something needs attention. On a very large Drive the weekly deep scan stays sampled; it never attempts full enumeration.

### Running scans on this host (verified recipe)

The canonical scan scripts live under the profile's data dir, **not** the
skill's own `scripts/`:

- **Deep scan (weekly, sampled):** `deep_scan_sampled.py` — NOT full enumeration.
  It writes one `scans/<folder_id>.json` record per curated root, plus a
  reserved `scans/__drive_root__.json` record holding files sitting loose at
  Drive root (those were invisible to analysis before 2026-09-27). It also
  prunes scan records whose folder is no longer a live root, so a trashed or
  orphaned subtree stops feeding every future run.
- **Light scan (two phases, in order):** `light_scan_phase1.py` (structural baseline
  check, aborts on >15% root drift) then `light_scan_phase2.py` (modifiedTime
  arrival query). There is no `run_light_scan.py`.
- **Deep (weekly, sampled):** `deep_scan_sampled.py` — NOT full enumeration.

All three live in `commons/data/ocas-bower/`.
Use `/usr/bin/python3` — a stray `python3` on PATH can resolve to a project
`.venv` that lacks `requests` and produces a *false* `auth_or_build_failed`
(see Error handling). Don't run `scripts/bower_full_scan.py` on a very large Drive; it
enumerates the full tree and times out.

Triage (read-only) is `bower_light_triage.py`. It signs in as `$OCAS_OPERATOR_EMAIL`,
or as `--account you@example.com` when given.

Exact commands, credential resolution, output artifacts, and the
`search_files`-phantom-path trap: `references/scan-execution.md`.

### Arrival detection
After every light scan, for each new/modified file: classify → check `pattern_key` against `auto_approved_patterns`. High-confidence match with automatic approval on: generate `approved` proposal and apply it. Otherwise, and for medium confidence: `pending`. No match: normal `pending`.

### Simulation
Read-only scan of specified folder → apply full analysis pipeline → print narrative report. No proposals, logs, journals, or state changes written. See `references/organization_rules.md` for simulation output format.

### Apply run
Description auto-writes first → sort by confidence tier → apply `apply_cap` → per-proposal staleness check → execute via Google Drive → log to `move_log.jsonl` → produce digest (suppressed in quiet mode if all succeeded) → write Action Journal.

Apply checklist — every item true before the run may be reported complete:

- [ ] Every proposal in the batch is approved
- [ ] `--dry-run` previewed first for batches touching starred files, medical folders, or a domain root
- [ ] Staleness re-checked per proposal immediately before execution (why: a file can move between scan and apply, and a stale proposal moves the wrong thing)
- [ ] `permissions_available: true` for every affected folder
- [ ] Destinations verified through the Drive API, not just written to the log
- [ ] `move_log.jsonl` entry count == executed proposal count; a mismatch is a failed run
- [ ] Any file missing at its destination reported as a **failed move**, not retried blindly (a stale retry can double-move)
- [ ] Action Journal written; digest respects quiet mode

### Undo run
Read move log records → staleness check → restore `previous_value` → execute reversal → log to `undo_log.jsonl` → record feedback → trigger pattern demotion if auto-approved → write Action Journal.


## I/O Example

Input: user asks "What's new in my Drive this week?"
Flow: `bower.scan.light` → arrival detection → `bower_light_triage.py --json`.
Output (abridged):
```json
{"run_id":"2031-01-14T02:00","arrivals":12,"proposals":[{"file_id":"...33 chars...","proposal":"move to Projects/","confidence":"high"}]}
```
No changes are applied unless the user has turned on automatic approval and the pattern is promoted; otherwise proposals stay `pending` for review.

## Error Handling

| Failure | Symptom | Handling |
|---------|---------|----------|
| Light scan aborts on drift | `light_scan_phase1.py` exits on >15% root drift | Run a fresh sampled deep scan to re-establish baseline before retrying |
| Interpreter mismatch | `ModuleNotFoundError: requests` or false `auth_or_build_failed` | Use `/usr/bin/python3`, not a project `.venv` python |
| Unsafe bundled scan | `scripts/bower_full_scan.py` times out / `invalid_grant` | Use `deep_scan_sampled.py` in `commons/data/ocas-bower/` instead |
| Missing folder permissions | All move proposals suppressed, description-only suggestions only | Verify scopes; rerun after permission fetch succeeds |
| Shared-file arrivals | Objects with `parents: null`, `ownedByMe: false` | Filter them out before generating proposals; never actionable |
| Lost append-only history | `.jsonl` replaced instead of appended | Use `terminal` with `>>`; never `write_file` on logs |
| Truncated Drive IDs | Wrong file moves / `notFound` | Preserve full 33-character IDs; never truncate |
| OAuth `invalid_grant` (fatal vs transient) | 401 on every call | Refresh token once; if it persists, re-auth; if only cron fails, check credential path |
| Analyzer reads 0 files | Proposals empty despite scan records | Scan-record key names drifted; inspect `scans/` JSON and align schema (see `references/analysis_schema.md`) |

## Gotchas

Top non-obvious traps (full list: `references/gotchas.md`, 24 entries):

- Bundled `scripts/bower_full_scan.py` is unsafe on a very large Drive — use the sampled script in `commons/data/ocas-bower/`.
- Light scans miss bulk-moved files unless the structural baseline check runs first.
- `location_outlier` proposals are title-keyword false positives unless reviewed.
- `write_file` overwrites `.jsonl` logs; append with `terminal` `>>`.
- Shared files surface in `modifiedTime` queries but are never actionable.
- All counts, pending proposals, and domains change over time — read `drive_digest.json` / `proposals.jsonl` rather than trusting numbers in this file.


## Decision model

Read these reference files before the operations they govern:

| File | When to read |
|------|-------------|
| `references/gotchas.md` | Before any scan or apply that could surprise you; 24 failure modes, symptom → fix |
| `references/scan-execution.md` | When a scan fails or a dependency looks missing; exact host commands, interpreter/credential resolution, baseline-check rationale |
| `references/organization_rules.md` | Before every `bower.analyze`; preference inference, pattern promotion, proposal rules, permission lookup, cap behavior |
| `references/domains.md` | Before every `bower.analyze`; domain detection, prescriptive/descriptive mode, filing rules per domain |
| `references/analysis_schema.md` | Before `bower.scan.deep` or `bower.analyze`; every data schema — profile, index, progress, proposals, move/undo/feedback logs, config |
| `references/decision-invariants.md` | Before every `bower.analyze` or `bower.apply`; the safety invariants that govern all operations |
| `references/signal_examples.md` | Before emitting signals; JSON schema for all five signal types |
| `references/scan-debug.md` | When debugging scan issues, resume failures, or light-scan anomalies |
| `references/light-scan-triage.md` | After a light scan; the cron deliverable — resolving parent IDs and grouping arrivals |
| `references/cron-drive-fallback.md` | When a scheduled scan hits OAuth/auth failures, or when wiring cron Drive access |
| `references/large-drive-scanning.md` | Before a founding deep scan on >10K items, or on cron timeout; sampled strategy and 500-error handling |
| `references/mcp-drive-tooling.md` | When driving Drive through MCP tooling instead of the python client |
| `references/drift-detection.md` | When a light scan detects major drift; why modifiedTime-only queries miss bulk moves |
| `references/spec-ocas-recovery.md` | Before implementing or auditing Recovery Behavior; the shared evidence/gap/degraded/compaction contract |
| `references/command_reference.md` | When you need full command flag descriptions and semantics |
| `references/okrs.md` | When reporting status/trend or reviewing targets; full OKR definitions |
| `references/storage-layout.md` | Before reading or writing any artifact by path; the full directory structure |
| `references/any-agent.md` | When Bower runs without Hermes, or another agent wants to search Drive; setup, search, MCP server |
| `references/interactive-menu.md` | When the user starts Bower without a request; the full two-level menu structure |
| `commons/data/ocas-bower/*.py` (canonical data dir) | When running scans or resolving artifact paths; runnable scripts + artifacts; bundled `scripts/` are stale. |

### Scripts

Every bundled script accepts `--help` (exit 0) and prints its own usage. Run
`python3 scripts/<name>.py --help` before using one; do not guess its flags.

| Script | Purpose | Notes |
|--------|---------|-------|
| `bower_light_triage.py` | Turn a light scan into a disorganization report | Read-only. The normal cron deliverable. Has `--json` |
| `bower_analyze.py` | `bower.analyze` over the canonical data dir | Usable but stale; prefer it over `bower_full_scan.py` |
| `bower_content_index.py` | Extract document *content* into `drive_content.db` | `--native` / `--uploaded` / `--ocr` passes; `--dry-run`, `--self-test`. Reads changed and cut files again. Its `--help` guard exits before any import or Drive call, so probing it is safe |
| `bower_describe.py` | Fill in empty file descriptions | Sends file text to a language model: ask first. Has `--dry-run` (which also sends it) and `--undo` |
| `bower_read_contents.py` | Read + summarize a folder's contents for deep scan | Bounded per run |
| `bower_resume_scan.py` | Resume an interrupted deep scan from `scans/` | Source of truth is the `scans/` dir, not a cursor |
| `bower_full_scan.py` | Bundled full deep scan | **Unsafe on a very large Drive** — times out and uses a hardcoded-credential path that triggers `invalid_grant`. Use the sampled script in `commons/data/ocas-bower/` instead |
| `bower_catalog.py` | List the documents in Drive into `drive.db` | Reads Drive, changes nothing. `--shared`, `--exclude FOLDER` |
| `bower_connector.py` | Search and read those documents, as JSON | Read-only, no Google sign-in, standard library only. Can use a passage index (`index`) and leave out folders and files |
| `bower_mcp.py` | The same search and read as an MCP server | For agents that cannot run a command. Needs the `mcp` package |
| `bower_mem_ingest.py` | Bower → Chronicle candidate extraction | Only when the user asks for it. Writes candidates with provenance to a file for review; never file counts or direct database writes |
| `test_bower_any_agent.py` | Tests for the list, search and MCP server | Made-up documents; network-free |
| `test_bower_content_index.py` | Unit tests for the content indexer's pure logic | Needs pytest; network-free by construction |
