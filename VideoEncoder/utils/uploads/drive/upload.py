from __future__ import print_function

import asyncio
import html
import math
import os.path
import time
from mimetypes import MimeTypes

import requests
from googleapiclient.http import MediaFileUpload
from pyrogram.errors.exceptions.bad_request_400 import MessageNotModified

from .... import BOT_HANDLE, BOT_NAME, LOGGER, app, drive_dir, index, log
from ...database.access_db import db
from . import DriveAPI
from .download import TimeFormatter, humanbytes, submit_thread


class Uploader(DriveAPI):
    def __init__(self):
        super(Uploader, self).__init__()
        self.__default_depth = 5
        self._output = None
        self._error = None
        self._progress = None
        self._is_finished = False

    def finish(self):
        self._is_finished = True

    def uploadFile(self, filePath, parentId):
        try:
            file_name = os.path.basename(filePath)
            mimetype = MimeTypes().guess_type(file_name)[0] or "application/octet-stream"

            file_metadata = {"name": file_name}
            if parentId is not None:
                file_metadata["parents"] = [parentId]

            media = MediaFileUpload(
                filePath,
                mimetype=mimetype,
                chunksize=50 * 1024 * 1024,
                resumable=True,
            )

            file = self.service.files().create(
                body=file_metadata,
                media_body=media,
                supportsAllDrives=True,
            )
            c_time = time.time()
            response = None
            while response is None:
                status, response = file.next_chunk(num_retries=5)
                if status:
                    f_size = status.total_size or 0
                    diff = max(time.time() - c_time, 0.001)
                    uploaded = status.resumable_progress or 0
                    percentage = (uploaded / f_size * 100) if f_size > 0 else 0.0
                    speed = round(uploaded / diff, 2)
                    eta = round((f_size - uploaded) / speed) if speed > 0 else 0
                    filled = max(0, min(10, math.floor(percentage / 10)))
                    bar = "█" * filled + "░" * (10 - filled)
                    self._progress = (
                        f"<b>☁️ {BOT_NAME} — Uploading to Drive: {percentage:.1f}%</b>\n"
                        f"[{bar}]\n"
                        f"<b>• Speed:</b> <code>{humanbytes(speed)}/s</code>\n"
                        f"<b>• Size:</b> <code>{humanbytes(f_size)}</code>\n"
                        f"<b>• ETA:</b> <code>{TimeFormatter(eta)}</code>\n\n"
                        f"<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
                    )
            file_id = response.get("id")
            self._output = self.get_drive_url(filePath, file_id)
        except Exception as e:
            self._error = str(e)
            LOGGER.error(f"Drive upload failed: {e}")
        finally:
            self.finish()

    def get_drive_url(self, filePath, file_id):
        filename = os.path.basename(filePath)
        drive_url = f"https://drive.google.com/file/d/{file_id}/view?usp=drivesdk"
        links = [f'<a href="{drive_url}">☁️ Drive</a>']
        if index:
            index_url = requests.utils.requote_uri(f"{index}/{filename}")
            view_url = index_url + "?a=view"
            links.append(f'<a href="{index_url}">📥 Index</a>')
            links.append(f'<a href="{view_url}">▶️ View</a>')
        return (
            f"<b>📁 {html.escape(filename)}</b>\n\n"
            + " | ".join(links)
            + f"\n\n<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
        )

    async def upload_to_drive(self, new_file, message, msg):
        await msg.edit_text(f"<b>☁️ {BOT_NAME} — Uploading to Google Drive...</b>")
        submit_thread(self.uploadFile, new_file, drive_dir)
        while not self._is_finished:
            if self._progress is not None:
                try:
                    await msg.edit(text=self._progress)
                except MessageNotModified:
                    pass
                except Exception:
                    pass
                await asyncio.sleep(4)
            else:
                await asyncio.sleep(1)

        if self._error:
            raise RuntimeError(self._error)

        if self._output:
            ms = await app.send_message(
                chat_id=message.chat.id,
                text=self._output,
                disable_web_page_preview=True,
            )
            targets = []
            active_log = await db.get_log_channel()
            if active_log is None:
                active_log = log
            if active_log:
                targets.append(int(active_log))
            if await db.get_auto_forward():
                for ch in await db.get_channels_list():
                    cid = ch.get("id")
                    if cid is not None and int(cid) not in targets:
                        targets.append(int(cid))

            for cid in targets:
                if cid == message.chat.id:
                    continue
                try:
                    await app.send_message(
                        chat_id=cid,
                        text=self._output,
                        disable_web_page_preview=True,
                    )
                except Exception as e:
                    LOGGER.warning(f"Could not post Drive link to channel {cid}: {e}")
            return ms.link
        return None
