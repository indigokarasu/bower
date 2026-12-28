"""Where Bower keeps its files.

Set BOWER_HOME to one folder and Bower keeps everything there: that is all an agent other than
Hermes needs. Without it, Bower uses the places a Hermes install already has. Each of these can
also be set on its own:

    BOWER_DATA_DIR      scans, proposals and logs
    BOWER_DRIVE_DB      drive.db, the list of files in Drive
    BOWER_CONTENT_DB    drive_content.db, the text of those files
    BOWER_GOOGLE_CREDENTIALS   a Google sign-in file (see bower_google.py)

BOWER_EXCLUDE_FOLDERS names folders, or paths such as Home/Leases, to leave alone, with all they hold, as a comma-separated
list: their files are not listed, their text is not read, and no search finds them.
"""
import os
from pathlib import Path


def _set(name):
    return Path(os.environ[name]).expanduser() if os.environ.get(name) else None


def hermes_home() -> Path:
    return _set("HERMES_HOME") or _set("OCAS_AGENT_ROOT") or Path.home() / ".hermes"


def hermes_root() -> Path:
    """The install a Hermes profile belongs to: profiles share its data folder."""
    home = hermes_home()
    return home.parent.parent if home.parent.name == "profiles" else home


def _hermes_places(sub):
    home, root = hermes_home(), hermes_root()
    return [home / sub, root / sub] + sorted(root.glob("profiles/*/" + sub))


def data_dir() -> Path:
    if _set("BOWER_DATA_DIR") or _set("BOWER_HOME"):
        return _set("BOWER_DATA_DIR") or _set("BOWER_HOME")
    places = _hermes_places("commons/data/ocas-bower")
    return next((p for p in places if p.is_dir()), places[0])


def _db(variable, name) -> str:
    if _set(variable):
        return str(_set(variable))
    return str((_set("BOWER_HOME") or hermes_root() / "data") / name)


def drive_db() -> str:
    return _db("BOWER_DRIVE_DB", "drive.db")


def content_db() -> str:
    return _db("BOWER_CONTENT_DB", "drive_content.db")


def ledger() -> str:
    return str((_set("BOWER_HOME") or hermes_root() / "data") / "bower_description_ledger.jsonl")


def excluded_folders() -> list:
    return [x.strip() for x in os.environ.get("BOWER_EXCLUDE_FOLDERS", "").split(",") if x.strip()]


def left_out(path, names) -> bool:
    """Is one of these folders, "Leases" or "Home/Leases", on the way to a file at "Home/Leases/2031"?"""
    def way(p):
        return "/%s/" % "/".join(x.strip() for x in str(p or "").lower().split("/"))
    return any(way(str(n).strip("/ ")) in way(path) for n in names)


def helper_dirs():
    """Where a Hermes install keeps its own Google sign-in helper."""
    return [p for p in _hermes_places("scripts") if p.is_dir()]
