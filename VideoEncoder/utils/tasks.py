import asyncio
import html
import os
import time
import traceback
from urllib.parse import unquote_plus

from pyrogram.errors.exceptions.bad_request_400 import (
    MessageIdInvalid,
    MessageNotModified,
)

from .. import BOT_NAME, LOGGER, data, download_dir, video_mimetype
from ..video_utils.audio_selector import AudioSelect
from .direct_link_generator import direct_link_generator
from .display_progress import progress_for_pyrogram
from .encoding import get_media_streams
from .helper import (
    delete_downloads,
    get_zip_folder,
    handle_encode,
    handle_extract,
    handle_url,
)
from .uploads.drive import _get_file_id
from .uploads.drive.download import Downloader


async def on_task_complete():
    delete_downloads()
    if not data:
        return
    del data[0]
    if not data:
        return
    message = data[0]

    text_content = message.text or message.caption

    if text_content:
        text = text_content.split(None, 1)
        command = text[0].lower()
        if "/ddl" in command:
            await handle_tasks(message, "url")
        elif "/batch" in command:
            await handle_tasks(message, "batch")
        elif "/dl" in command:
            await handle_tasks(message, "tg")
        elif "/af" in command:
            await handle_tasks(message, "af")
        else:
            if message.document or message.video:
                if message.document and message.document.mime_type not in video_mimetype:
                    await on_task_complete()
                    return
                await handle_tasks(message, "tg")
    else:
        if message.document and message.document.mime_type not in video_mimetype:
            await on_task_complete()
            return
        await handle_tasks(message, "tg")


async def handle_tasks(message, mode):
    msg = None
    try:
        msg = await message.reply_text(f"<b>💠 {BOT_NAME} — Initializing download...</b>")
        if mode == "tg":
            await tg_task(message, msg)
        elif mode == "url":
            await url_task(message, msg)
        elif mode == "af":
            await af_task(message, msg)
        else:
            await batch_task(message, msg)
    except MessageNotModified:
        pass
    except IndexError:
        return
    except MessageIdInvalid:
        if msg:
            try:
                await msg.edit("<b>🛑 Download Cancelled!</b>")
            except Exception:
                pass
    except FileNotFoundError:
        LOGGER.error("[FileNotFoundError]: Process may have been cancelled.")
        LOGGER.error(traceback.format_exc())
    except Exception as e:
        LOGGER.error(traceback.format_exc())
        await message.reply(text=f"<b>❌ Error:</b> <code>{html.escape(str(e))}</code>")
    finally:
        await on_task_complete()


async def tg_task(message, msg):
    filepath = await handle_tg_down(message, msg)
    if not filepath:
        await msg.edit("<b>❌ Download failed or no media file found.</b>")
        return
    await msg.edit(f"<b>🎬 {BOT_NAME} — Starting FFmpeg encode...</b>")
    await handle_encode(filepath, message, msg)


async def af_task(message, msg):
    filepath = await handle_tg_down(message, msg)
    if not filepath:
        await msg.edit("<b>❌ Download failed or no media file found.</b>")
        return

    streams = get_media_streams(filepath)
    if not streams:
        await msg.edit("<b>❌ Could not retrieve media streams from this file.</b>")
        if os.path.isfile(filepath):
            os.remove(filepath)
        return

    audio_count = sum(1 for s in streams if s.get("codec_type") == "audio")
    if audio_count < 2:
        await msg.edit(
            f"<b>ℹ️ This file only has {audio_count} audio track(s).</b>\n"
            f"At least 2 audio tracks are required for <code>/af</code> reordering. Use <code>/dl</code> to encode directly."
        )
        if os.path.isfile(filepath):
            os.remove(filepath)
        return

    selector = AudioSelect(message._client, message)
    try:
        await msg.delete()
    except Exception:
        pass

    audio_map, _ = await selector.get_buttons(streams)

    if audio_map == -1:
        if os.path.isfile(filepath):
            try:
                os.remove(filepath)
            except OSError:
                pass
        return

    msg = await message.reply(f"<b>🎬 {BOT_NAME} — Encoding with custom audio order...</b>")
    await handle_encode(filepath, message, msg, audio_map)


async def url_task(message, msg):
    filepath = await handle_download_url(message, msg, False)
    if not filepath:
        return
    await msg.edit_text(f"<b>🎬 {BOT_NAME} — Starting FFmpeg encode...</b>")
    await handle_encode(filepath, message, msg)


async def batch_task(message, msg):
    if message.reply_to_message:
        filepath = await handle_tg_down(message, msg, mode="reply")
    else:
        filepath = await handle_download_url(message, msg, True)
    if not filepath:
        await msg.edit("<b>❌ No archive or folder found for batch encode!</b>")
        return
    if os.path.isfile(filepath):
        path = await get_zip_folder(filepath)
        await handle_extract(filepath)
        if not os.path.isdir(path):
            await msg.edit("<b>❌ Archive extraction failed!</b>")
            return
        filepath = path
    if os.path.isdir(filepath):
        path = filepath
    else:
        await msg.edit("<b>❌ Batch source could not be resolved.</b>")
        return

    await msg.edit(f"<b>📦 {BOT_NAME} — Batch Encode Started!</b>")
    sentfiles = []
    for dirpath, _subdir, files_ in sorted(os.walk(path)):
        for i in sorted(files_):
            msg_ = await message.reply(f"<b>🎬 Encoding:</b> <code>{html.escape(i)}</code>")
            fpath = os.path.join(dirpath, i)
            try:
                await msg.edit(f"<b>📦 {BOT_NAME} — Batch Encoding</b>\n<b>• Current:</b> <code>{html.escape(i)}</code>")
            except Exception:
                pass
            try:
                url = await handle_encode(fpath, message, msg_)
            except Exception as e:
                await msg_.edit(f"<b>❌ Failed:</b> <code>{html.escape(str(e))}</code>\n<i>Continuing batch...</i>")
                continue
            else:
                sentfiles.append((i, url))

    text = f"<b>✨ {BOT_NAME} — #EncodedFiles</b>\n\n"
    quote = True
    first_index = None
    all_amount = 1
    for filename, filelink in sentfiles:
        if filelink and str(filelink).startswith("http"):
            atext = f"• <a href=\"{filelink}\">{html.escape(filename)}</a>\n"
        else:
            atext = f"• {html.escape(filename)}\n"
        futtext = text + atext
        if all_amount > 100 or len(futtext) > 3900:
            thing = await message.reply_text(text, quote=quote, disable_web_page_preview=True)
            if first_index is None:
                first_index = thing
            quote = False
            futtext = atext
            all_amount = 1
            await asyncio.sleep(3)
        all_amount += 1
        text = futtext

    if not sentfiles:
        text = "<b>ℹ️ No files were encoded in this batch.</b>"
    thing = await message.reply_text(text, quote=quote, disable_web_page_preview=True)
    if first_index is None:
        first_index = thing
    summary_link = first_index.link or "See message below"
    await msg.edit(
        f"<b>✅ {BOT_NAME} — Batch Encode Complete!</b>\n<b>• Summary:</b> {summary_link}",
        disable_web_page_preview=True,
    )


async def handle_download_url(message, msg, batch):
    raw_arg = message.text.split(None, 1)[1].strip()
    custom_file_name = None

    if "|" in raw_arg and not batch:
        url, c_file_name = raw_arg.split("|", maxsplit=1)
        url = url.strip()
        if c_file_name.strip():
            custom_file_name = c_file_name.strip()
    elif " " in raw_arg and not batch:
        parts = raw_arg.split()
        url = parts[0]
        if len(parts) > 1:
            custom_file_name = " ".join(parts[1:])
    else:
        url = raw_arg

    downloader_drive = None
    if "drive.google.com" in url:
        file_id = _get_file_id(url)
        downloader_drive = Downloader()
        if not custom_file_name:
            custom_file_name = downloader_drive.name(file_id)
    else:
        direct = direct_link_generator(url)
        if direct:
            url = direct
        if not custom_file_name:
            custom_file_name = unquote_plus(os.path.basename(url.split("?")[0]))

    if not custom_file_name:
        custom_file_name = f"video_{int(time.time())}.mkv"

    filepath = os.path.join(download_dir, custom_file_name)
    if "drive.google.com" in url:
        if downloader_drive is None:
            downloader_drive = Downloader()
        await downloader_drive.handle_drive(msg, url, custom_file_name, batch)
    else:
        await handle_url(url, filepath, msg)
    return filepath


async def handle_tg_down(message, msg, mode="no_reply"):
    c_time = time.time()

    if message.reply_to_message and (
        message.reply_to_message.video or message.reply_to_message.document
    ):
        target_msg = message.reply_to_message
    elif message.video or message.document:
        target_msg = message
    elif mode == "reply" and message.reply_to_message:
        target_msg = message.reply_to_message
    else:
        return None

    path = await target_msg.download(
        file_name=os.path.join(download_dir, ""),
        progress=progress_for_pyrogram,
        progress_args=("📥 Downloading from Telegram...", msg, c_time),
    )
    return path
