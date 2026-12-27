"""Google Drive for Bower's scripts, whichever agent runs them.

BOWER_GOOGLE_CREDENTIALS names a sign-in file with client_id, client_secret and refresh_token, as
Google's own tools write it. Without it, Bower uses the sign-in helper of a Hermes install.
Needs google-api-python-client and google-auth.
"""
import os
import sys

import bower_paths

DRIVE = "https://www.googleapis.com/auth/drive"


def _own(name, version):
    path = os.environ.get("BOWER_GOOGLE_CREDENTIALS")
    if not path:
        return None
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    # no scopes here: a sign-in allows what it was made for, and asking for more is refused
    return build(name, version, credentials=Credentials.from_authorized_user_file(os.path.expanduser(path)), cache_discovery=False)


def _helper(*names):
    for folder in reversed(bower_paths.helper_dirs()):
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
    for name in names:
        try:
            return __import__(name)
        except ModuleNotFoundError as e:
            if e.name != name:
                raise
    raise SystemExit("Bower has no way into Google Drive. Set BOWER_GOOGLE_CREDENTIALS to a sign-in file; "
                     "references/any-agent.md says how to make one.")


def get_service(name="drive", version="v3", scopes=(DRIVE,), account=None):
    got = _own(name, version)
    if got:
        return got
    more = {"account": account} if account else {}
    return _helper("google_auth_mcp", "google_auth").get_service(name, version, list(scopes), **more)


def get_drive_service():
    got = _own("drive", "v3")
    if got:
        return got
    helper = _helper("google_auth", "google_auth_mcp")
    return helper.get_drive_service() if hasattr(helper, "get_drive_service") else helper.get_service("drive", "v3", [DRIVE])
