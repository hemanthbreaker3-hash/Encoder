import os
import time

from pyrogram import enums

from ... import LOGGER, app, download_dir, log
from ..database.access_db import db
from ..display_progress import progress_for_pyrogram
from ..encoding import get_duration, get_thumbnail, get_width_height


async def _get_target_channels():
    """Return deduplicated list of (optional log channel + enabled dump channels)."""
    targets = []
    try:
        active_log = await db.get_log_channel()
        if active_log is None:
            active_log = log
        if active_log:
            targets.append(int(active_log))
    except Exception:
        if log:
            targets.append(int(log))

    try:
        if await db.get_auto_forward():
            for ch in await db.get_channels_list():
                cid = ch.get("id")
                if cid is not None and int(cid) not in targets:
                    targets.append(int(cid))
    except Exception as e:
        LOGGER.warning(f"Could not read dump channels: {e}")

    return targets


async def upload_to_tg(new_file, message, msg):
    c_time = time.time()
    filename = os.path.basename(new_file)
    duration = get_duration(new_file) or 0

    custom_thumb = await db.get_thumbnail(message.from_user.id)
    thumb = None
    if custom_thumb:
        try:
            thumb = await app.download_media(
                custom_thumb,
                file_name=os.path.join(download_dir, f"{time.time()}.jpg"),
            )
        except Exception as e:
            LOGGER.warning(f"Custom thumbnail download failed, falling back to auto-thumb: {e}")
            thumb = None

    if not thumb:
        thumb = get_thumbnail(new_file, download_dir, duration / 4 if duration > 0 else 0)

    width, height = get_width_height(new_file)

    if await db.get_upload_as_doc(message.from_user.id) is True:
        link = await upload_doc(message, msg, c_time, filename, new_file, thumb=thumb)
    else:
        link = await upload_video(
            message, msg, new_file, filename, c_time, thumb, duration, width, height
        )

    if thumb and os.path.isfile(thumb):
        try:
            os.remove(thumb)
        except OSError:
            pass

    return link


async def upload_video(message, msg, new_file, filename, c_time, thumb, duration, width, height):
    resp = await message.reply_video(
        new_file,
        supports_streaming=True,
        parse_mode=enums.ParseMode.DISABLED,
        caption=filename,
        thumb=thumb,
        duration=duration,
        width=width,
        height=height,
        progress=progress_for_pyrogram,
        progress_args=("📤 Uploading Video...", msg, c_time),
    )
    if resp and resp.video:
        for chat_id in await _get_target_channels():
            if chat_id == message.chat.id:
                continue
            try:
                await app.send_video(
                    chat_id,
                    resp.video.file_id,
                    thumb=thumb,
                    caption=filename,
                    duration=duration,
                    width=width,
                    height=height,
                    parse_mode=enums.ParseMode.DISABLED,
                )
            except Exception as e:
                LOGGER.warning(f"Could not post uploaded video to channel {chat_id}: {e}")

    return resp.link if resp else None


async def upload_doc(message, msg, c_time, filename, new_file, thumb=None):
    resp = await message.reply_document(
        new_file,
        thumb=thumb,
        caption=filename,
        parse_mode=enums.ParseMode.DISABLED,
        progress=progress_for_pyrogram,
        progress_args=("📤 Uploading Document...", msg, c_time),
    )
    if resp and resp.document:
        for chat_id in await _get_target_channels():
            if chat_id == message.chat.id:
                continue
            try:
                await app.send_document(
                    chat_id,
                    resp.document.file_id,
                    caption=filename,
                    parse_mode=enums.ParseMode.DISABLED,
                )
            except Exception as e:
                LOGGER.warning(f"Could not post uploaded document to channel {chat_id}: {e}")

    return resp.link if resp else None
