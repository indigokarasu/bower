# Bower with any agent

Bower was built for Hermes, and its parts run without it, on a server or on your own computer. An agent that reads `SKILL.md` files (Claude Code, Codex, Hermes) can do everything the skill describes. Any other agent can search and read your Drive documents through the MCP server below.

You need Python 3.10 or newer.

## 1. Pick a folder

Everything Bower keeps goes in one folder. Set it for every command here and for the agent:

```bash
export BOWER_HOME=~/bower-data
mkdir -p "$BOWER_HOME" && chmod 700 "$BOWER_HOME"
```

A Hermes install needs none of this: without `BOWER_HOME`, Bower uses the same folders as before.

## 2. Let it into Drive

Bower's scripts that talk to Drive need Google's client library:

```bash
pip install google-api-python-client google-auth google-auth-oauthlib
```

Then make a sign-in file, once:

1. In the [Google Cloud console](https://console.cloud.google.com/), make a project, turn on the Google Drive API, and make an OAuth client of the type "Desktop app". Download its JSON file.
2. Run this on a computer with a browser, with the path of that file:

```bash
python3 - client_secret.json <<'EOF'
import os, sys
from google_auth_oauthlib.flow import InstalledAppFlow
flow = InstalledAppFlow.from_client_secrets_file(sys.argv[1], ["https://www.googleapis.com/auth/drive.readonly"])
path = os.path.expanduser("~/bower-google.json")
with open(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w") as f:
    f.write(flow.run_local_server(port=0).to_json())
print("saved", path)
EOF
export BOWER_GOOGLE_CREDENTIALS=~/bower-google.json
```

That sign-in can only read. To let Bower move files or write descriptions, use `https://www.googleapis.com/auth/drive` instead. The file is a key to your Drive, so keep it private.

## 3. List and read the documents

```bash
python3 scripts/bower_catalog.py              # the list: names, folders, dates
python3 scripts/bower_content_index.py --native --uploaded    # the text in Docs, Sheets, Slides and PDFs
python3 scripts/bower_catalog.py              # joins that text into the list
```

The second one needs `pdftotext` for PDFs (`apt install poppler-utils`, or `brew install poppler`). It stops after 30 minutes and carries on where it was the next time. Run the three daily to keep up.

To leave folders out, with all they hold, set `BOWER_EXCLUDE_FOLDERS="Old backups,Photos"` before you run them. Those files are not listed, their text is not read, and no search finds them. Text that was read before you excluded a folder stays in `drive_content.db`, where no search looks.

## 4. Search from the agent

An agent that can run a command:

```bash
python3 scripts/bower_connector.py search '{"query": "lease renewal"}'
python3 scripts/bower_connector.py get '{"id": "FILE_ID"}'
```

An agent that takes MCP servers (`pip install "mcp>=1.10,<2"` first). This is the entry for one that starts the server itself, such as Claude Desktop or Cursor; use full paths:

```json
{"mcpServers": {"bower": {"command": "python3", "args": ["/path/to/bower/scripts/bower_mcp.py"], "env": {"BOWER_HOME": "/path/to/bower-data"}}}}
```

In Claude Code:

```bash
claude mcp add bower --env BOWER_HOME=$HOME/bower-data -- python3 /path/to/bower/scripts/bower_mcp.py
```

For an agent on another machine, run it as a web server with a secret of your own:

```bash
export BOWER_MCP_TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
echo "$BOWER_MCP_TOKEN"        # the agent needs it
python3 scripts/bower_mcp.py --http 127.0.0.1:8791 --host drive.example.com
```

Put a proxy with HTTPS in front of it, and give the agent `https://drive.example.com/mcp` with the header `Authorization: Bearer` and the token. An agent that only accepts a sign-in page, and no header, needs a gateway in between.

It has three tools: `drive_search`, `drive_read` and `drive_status`. None of them can change Drive.

`BOWER_CONNECTOR_OPTIONS='{"exclude_folders": ["Taxes"]}'` keeps a folder from the agent without taking it out of Bower's own list.

## With Chronicle, if you use it

Bower works without [Chronicle](https://github.com/indigokarasu/chronicle-agent-context-and-memory), and Chronicle without Bower. If you have both, name `scripts/bower_connector.py` as a connector in Chronicle's settings, and one search covers your memories and your documents. Chronicle's `docs/connectors.md` shows the entry. The options are `db`, `content` and `exclude_folders`; without them it finds the files as above. The connector suggests no facts for memory.

To check it against Chronicle's shared test: `CHRONICLE_REPO=/path/to/chronicle python3 -m pytest scripts`.
