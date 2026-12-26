from __future__ import print_function

import asyncio
import html
import io
import math
import os
import re
import time
from concurrent.futures import Future, ThreadPoolExecutor
from signal import SIG_DFL, signal
from typing import Any, Callable

try:
    from signal import SIGPIPE
except ImportError:
    SIGPIPE = None

from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload
from pyrogram.errors.exceptions.bad_request_400 import MessageNotModified

from .... import BOT_HANDLE, BOT_NAME, LOGGER, download_dir as dir
from ...display_progress import TimeFormatter, humanbytes
from . import G_DRIVE_DIR_MIME_TYPE, DriveAPI, _get_file_id

if SIGPIPE:
    signal(SIGPIPE, SIG_DFL)


def _safe_drive_name(name: str, fallback: str = "drive_item") -> str:
    clean = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (name or "").strip()).strip(". ")
    return clean[:180] if clean else fallback


class Downloader(DriveAPI):
    def __init__(self):
        super(Downloader, self).__init__()
        self.DEFAULT_STORAGE_PATH = "drive_content"
        self._name = ""
        self._completed = 0
        self._list = 1
        self._output = None
        self._progress = None
        self._is_finished = False
        self._downloaded_path = None

    def finish(self):
        self._is_finished = True

    def name(self, file_id):
        drive_file = (
            self.service.files()
            .get(fileId=file_id, supportsAllDrives=True, fields="id, name, mimeType, size")
            .execute()
        )
        return drive_file["name"]

    def _create_server_dir(self, current_path: str, folder_name: str) -> str:
        path = os.path.join(current_path, _safe_drive_name(folder_name, "folder"))
        os.makedirs(path, exist_ok=True)
        return path

    def _list_drive_dir(self, file_id: str):
        query = f"'{file_id}' in parents and trashed = false"
        fields = "nextPageToken, files(id, name, mimeType)"
        page_token = None
        page_size = 100
        files = []
        while True:
            response = (
                self.service.files()
                .list(
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                    q=query,
                    spaces="drive",
                    fields=fields,
                    pageToken=page_token,
                    pageSize=page_size,
                    corpora="allDrives",
                    orderBy="folder, name",
                )
                .execute()
            )
            files.extend(response.get("files", []))
            page_token = response.get("nextPageToken", None)
            if page_token is None:
                break
        return files

    def download(self, file_id: str, name: str, target_dir: str = None):
        dest_root = target_dir or dir
        os.makedirs(dest_root, exist_ok=True)
        try:
            drive_file = (
                self.service.files()
                .get(fileId=file_id, fields="id, name, mimeType", supportsAllDrives=True)
                .execute()
            )
            if drive_file["mimeType"] == G_DRIVE_DIR_MIME_TYPE:
                path = self._create_server_dir(dest_root, drive_file["name"])
                self._downloaded_path = path
                self.downloadFolder(path, file_id=drive_file["id"])
            else:
                safe_name = _safe_drive_name(name or drive_file["name"], "drive_file")
                self._downloaded_path = os.path.join(dest_root, safe_name)
                self.downloadFile(dest_root, safe_name, file_id=drive_file["id"])
        except Exception as e:
            self._output = e
            LOGGER.error(f"Drive download failed: {e}")
        finally:
            self.finish()

    def downloadFolder(self, path: str, file_id: str = None, **kwargs):
        folder_id = file_id or kwargs.get("id")
        files = self._list_drive_dir(folder_id)
        if not files:
            return
        self._list += len(files)
        for file_ in files:
            mime = file_.get("mimeType", "")
            if mime == G_DRIVE_DIR_MIME_TYPE:
                path_ = self._create_server_dir(path, file_["name"])
                self.downloadFolder(path_, file_id=file_["id"])
            elif mime.startswith("application/vnd.google-apps."):
                # Skip non-binary native Google Docs/Sheets/Slides
                continue
            else:
                self.downloadFile(path, _safe_drive_name(file_["name"], "file"), file_id=file_["id"])

    def downloadFile(self, path: str, name: str, file_id: str = None, **kwargs):
        fid = file_id or kwargs.get("id")
        self._name = name
        request = self.service.files().get_media(fileId=fid, supportsAllDrives=True)
        out_fp = os.path.join(path, _safe_drive_name(name, "drive_file"))
        fh = io.FileIO(out_fp, mode="wb")
        try:
            downloader = MediaIoBaseDownload(fh, request, chunksize=50 * 1024 * 1024)
            c_time = time.time()
            done = False
            while not done:
                status, done = downloader.next_chunk(num_retries=5)
                if status:
                    downloaded = status.resumable_progress or 0
                    f_size = status.total_size or 0
                    diff = max(time.time() - c_time, 0.001)
                    progress = (downloaded / f_size * 100) if f_size > 0 else 0.0
                    speed = round(downloaded / diff, 2)
                    eta = round((f_size - downloaded) / speed) if speed > 0 else 0
                    filled = max(0, min(10, math.floor(progress / 10)))
                    bar = "█" * filled + "░" * (10 - filled)
                    self._progress = (
                        f"<b>📥 {BOT_NAME} — Downloading from Drive</b>\n"
                        f"<code>{html.escape(self._name)}</code>\n"
                        f"[{bar}] <code>{progress:.1f}%</code>\n"
                        f"<b>• Completed:</b> {self._completed}/{self._list} | <b>ETA:</b> {TimeFormatter(eta)}\n"
                        f"<b>• Speed:</b> {humanbytes(speed)}/s | <b>Size:</b> {humanbytes(f_size)}\n\n"
                        f"<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
                    )
        except Exception as e:
            LOGGER.error(f"Drive downloadFile error: {e}")
            raise
        else:
            self._completed += 1
        finally:
            fh.close()

    async def download_to_dir(self, msg, url: str, dest_dir: str, allow_folder: bool = True) -> tuple[str, str]:
        """
        Download a Google Drive file OR folder recursively into `dest_dir`.
        Returns (local_file_or_folder_path, original_drive_name).
        """
        file_id = _get_file_id(url)
        if not file_id:
            raise RuntimeError("Could not extract Google Drive file/folder ID from link.")
        drive_file = await asyncio.to_thread(
            lambda: self.service.files()
            .get(fileId=file_id, fields="id, name, mimeType", supportsAllDrives=True)
            .execute()
        )
        orig_name = drive_file.get("name") or "drive_item"
        if drive_file.get("mimeType") == G_DRIVE_DIR_MIME_TYPE and not allow_folder:
            raise RuntimeError("This is a Google Drive folder. Use /batch or /merge for folders.")

        self._name = orig_name
        self._completed = 0
        self._list = 1
        self._output = None
        self._progress = None
        self._is_finished = False
        self._downloaded_path = None

        submit_thread(self.download, file_id, orig_name, dest_dir)
        while not self._is_finished:
            if self._progress:
                try:
                    await msg.edit(text=self._progress)
                except MessageNotModified:
                    pass
                except Exception:
                    pass
                await asyncio.sleep(3)
            else:
                await asyncio.sleep(1)

        if isinstance(self._output, HttpError):
            raise RuntimeError(f"Drive Error: {self._output._get_reason()}")
        if isinstance(self._output, Exception):
            raise RuntimeError(f"Drive Download Failed: {self._output}")
        if not self._downloaded_path or not os.path.exists(self._downloaded_path):
            raise RuntimeError("Drive download completed but output path was not found.")
        return self._downloaded_path, orig_name

    async def handle_drive(self, msg, url: str, custom_file_name: str, batch: bool):
        file_id = _get_file_id(url)
        if not file_id:
            await msg.edit("<b>❌ Invalid Google Drive URL.</b>")
            return None
        drive_file = (
            self.service.files()
            .get(fileId=file_id, fields="id, name, mimeType", supportsAllDrives=True)
            .execute()
        )
        if drive_file["mimeType"] == G_DRIVE_DIR_MIME_TYPE and not batch:
            await msg.edit("<b>⚠️ This is a Google Drive folder. Use <code>/batch</code> or <code>/merge</code> instead.</b>")
            raise IndexError
        self._name = self.name(file_id)
        submit_thread(self.download, file_id, custom_file_name, dir)
        while not self._is_finished:
            if self._progress:
                try:
                    await msg.edit(text=self._progress)
                except MessageNotModified:
                    pass
                except Exception:
                    pass
                await asyncio.sleep(4)
            else:
                await asyncio.sleep(1)

        if isinstance(self._output, HttpError):
            out = f"<b>❌ Drive Error:</b> <code>{self._output._get_reason()}</code>"
            await msg.edit(text=out)
            return None
        if isinstance(self._output, Exception):
            await msg.edit(text=f"<b>❌ Drive Download Failed:</b> <code>{self._output}</code>")
            return None
        return "Done"


_EXECUTOR = ThreadPoolExecutor((os.cpu_count() or 2) + 4)


def submit_thread(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Future:
    """Submit task to thread pool."""
    return _EXECUTOR.submit(func, *args, **kwargs)
