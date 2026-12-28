# bower

<p align="center">
<img src="./assets/readme/hero.jpg" width="100%" alt="Bower: automatic Google Drive organizer — scans, categorizes, and reorganizes Drive files using personalized preferences.">
</p>

bower — Bower: automatic Google Drive organizer — scans, categorizes, and reorganizes Drive files using personalized preferences.


> Operational skill for the OCAS family.

## What it does

Bower scans Google Drive structure and content, builds a personalized preference profile based on your existing organization patterns, applies domain-specific logic for categorization, and executes non-destructive moves (no deletions — only renames, moves, and description updates).

## Use it from any agent

Bower runs with Hermes, with Claude, or with any agent that can run a command or use an MCP server, on a server or on your own computer. It lists the documents in your Drive, reads their text, and lets the agent search them:

```bash
python3 scripts/bower_connector.py search '{"query": "lease renewal"}'
```

[references/any-agent.md](references/any-agent.md) has the setup, step by step. Searching never changes Drive. An existing Hermes install keeps working as it is.

## What it reads, keeps and sends

Bower reads the names and the text of your Drive files, long ones up to 250,000 characters, and keeps a copy on your computer to search in. Folders you name in `BOWER_EXCLUDE_FOLDERS` are left out. It moves and renames only what you approve, schedules nothing unless you say so, and never deletes.

One optional script, `bower_describe.py`, sends the first 4,000 characters of each document to a language model of your choice, to write a description for files that have none. The search and the scans don't need it. If you also have the `jeveer` skill, the analysis sends it folder names and a few file names.

## What it needs

- Python 3.10 or newer, and a Google sign-in for Drive (the search itself needs neither Google nor a package)
- `pdftotext` to read PDFs, and `tesseract` to read scanned ones
- The `mcp` package, only for the MCP server

---

*Bower is part of the [OCAS Agent Suite](https://github.com/indigokarasu).*

