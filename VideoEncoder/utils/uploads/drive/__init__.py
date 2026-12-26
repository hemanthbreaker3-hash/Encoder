from __future__ import print_function

import os
import pickle
import re
import urllib.parse as urlparse
from urllib.parse import parse_qs

from google.auth.transport.requests import Request
from googleapiclient.discovery import build

G_DRIVE_DIR_MIME_TYPE = "application/vnd.google-apps.folder"
G_DRIVE_FILE_LINK = "https://drive.google.com/open?id={}"
G_DRIVE_FOLDER_LINK = "https://drive.google.com/drive/folders/{}"
SCOPES = ["https://www.googleapis.com/auth/drive"]
TOKEN_PICKLE_PATH = "token.pickle"


def has_token_pickle() -> bool:
    return os.path.isfile(TOKEN_PICKLE_PATH) and os.path.getsize(TOKEN_PICKLE_PATH) > 0


def _get_file_id(link: str):
    if not link:
        return None
    raw = str(link).strip()
    patterns = [
        r"/folders/([-\w]{10,})",
        r"/file/d/([-\w]{10,})",
        r"/d/([-\w]{10,})",
    ]
    for pat in patterns:
        m = re.search(pat, raw)
        if m:
            return m.group(1)
    parsed = urlparse.urlparse(raw)
    ids = parse_qs(parsed.query).get("id")
    if ids:
        return ids[0]
    return None


class DriveAPI:
    def __init__(self):
        self.creds = None

        if has_token_pickle():
            with open(TOKEN_PICKLE_PATH, "rb") as token:
                self.creds = pickle.load(token)

        if not self.creds:
            raise RuntimeError(
                "Google Drive token.pickle is not set. Upload token.pickle via /panel → GDrive Token."
            )

        if not self.creds.valid:
            if getattr(self.creds, "expired", False) and getattr(self.creds, "refresh_token", None):
                self.creds.refresh(Request())
                with open(TOKEN_PICKLE_PATH, "wb") as token:
                    pickle.dump(self.creds, token)
                try:
                    os.chmod(TOKEN_PICKLE_PATH, 0o600)
                except OSError:
                    pass
            else:
                raise RuntimeError(
                    "Google Drive token.pickle is expired or invalid. Re-upload a fresh token.pickle via /panel → GDrive Token."
                )

        self.service = build("drive", "v3", credentials=self.creds, cache_discovery=False)

    def listFolders(self):
        try:
            page_token = None
            folders = []
            while True:
                response = (
                    self.service.files()
                    .list(
                        q="mimeType='application/vnd.google-apps.folder'",
                        spaces="drive",
                        fields="nextPageToken, files(id, name)",
                        pageToken=page_token,
                    )
                    .execute()
                )
                for file in response.get("files", []):
                    folders.append((file.get("name"), file.get("id")))
                page_token = response.get("nextPageToken", None)
                if page_token is None:
                    break
            return folders
        except Exception as e:
            print(str(e))
            return None
