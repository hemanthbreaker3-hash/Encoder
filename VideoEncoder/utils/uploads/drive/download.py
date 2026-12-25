from __future__ import print_function

import asyncio
import html
import io
import math
import os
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
        path = os.path.join(current_path, folder_name)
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

    def download(self, file_id: str, name: str):
        try:
            drive_file = (
                self.service.files()
                .get(fileId=file_id, fields="id, name, mimeType", supportsAllDrives=True)
                .execute()
            )
            if drive_file["mimeType"] == G_DRIVE_DIR_MIME_TYPE:
                path = self._create_server_dir(dir, drive_file["name"])
                self.downloadFolder(path, **drive_file)
            else:
                self.downloadFile(dir, **drive_file)
        except Exception as e:
            self._output = e
            LOGGER.error(f"Drive download failed: {e}")
        finally:
            self.finish()

    def downloadFolder(self, path: str, **kwargs):
        files = self._list_drive_dir(kwargs["id"])
        if not files:
            return
        self._list += len(files)
        for file_ in files:
            if file_["mimeType"] == G_DRIVE_DIR_MIME_TYPE:
                path_ = self._create_server_dir(path, file_["name"])
                self.downloadFolder(path_, **file_)
            else:
                self.downloadFile(path, **file_)

    def downloadFile(self, path: str, name: str, **kwargs):
        request = self.service.files().get_media(fileId=kwargs["id"], supportsAllDrives=True)
        fh = io.FileIO(os.path.join(path, name), mode="wb")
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
        else:
            self._completed += 1
        finally:
            fh.close()

    async def handle_drive(self, msg, url: str, custom_file_name: str, batch: bool):
        file_id = _get_file_id(url)
        drive_file = (
            self.service.files()
            .get(fileId=file_id, fields="id, name, mimeType", supportsAllDrives=True)
            .execute()
        )
        if drive_file["mimeType"] == G_DRIVE_DIR_MIME_TYPE and not batch:
            await msg.edit("<b>⚠️ This is a Google Drive folder. Use <code>/batch</code> instead.</b>")
            raise IndexError
        self._name = self.name(file_id)
        submit_thread(self.download, file_id, custom_file_name)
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
