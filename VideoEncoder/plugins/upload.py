import html
import os
import time

from pyrogram import Client, filters
from pyrogram.errors.exceptions.bad_request_400 import MessageIdInvalid

from .. import BOT_NAME, download_dir
from ..utils.encoding import get_duration, get_thumbnail, get_width_height
from ..utils.helper import check_chat
from ..utils.uploads.drive.upload import Uploader
from ..utils.uploads.telegram import upload_doc, upload_video


@Client.on_message(filters.command("dupload"))
async def docupload(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    c_time = time.time()
    file = os.path.expanduser(" ".join(message.command[1:])).strip()
    if not file:
        await message.reply("<b>⚠️ Usage:</b> <code>/dupload [filepath]</code>")
        return
    if not os.path.isfile(file):
        await message.reply(f"<b>❌ File not found:</b> <code>{html.escape(file)}</code>")
        return

    reply = await message.reply(f"<b>📤 Uploading document:</b> <code>{html.escape(file)}</code>...")
    filename = os.path.basename(file)

    try:
        await upload_doc(message, reply, c_time, filename, file)
    except Exception as e:
        await reply.edit(f"<b>❌ Error while uploading:</b> <code>{html.escape(str(e))}</code>")
    else:
        await reply.delete()


@Client.on_message(filters.command("vupload"))
async def videoupload(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    c_time = time.time()
    file = os.path.expanduser(" ".join(message.command[1:])).strip()
    if not file:
        await message.reply_text("<b>⚠️ Usage:</b> <code>/vupload [filepath]</code>")
        return
    if not os.path.isfile(file):
        await message.reply_text(f"<b>❌ File not found:</b> <code>{html.escape(file)}</code>")
        return

    filename = os.path.basename(file)
    duration = get_duration(file) or 0
    thumb = get_thumbnail(file, download_dir, duration / 4 if duration > 0 else 0)
    width, height = get_width_height(file)
    reply = await message.reply_text(f"<b>📤 Uploading video:</b> <code>{html.escape(file)}</code>...")
    try:
        await upload_video(message, reply, file, filename, c_time, thumb, duration, width, height)
    except Exception as e:
        await reply.edit(f"<b>❌ Error while uploading:</b> <code>{html.escape(str(e))}</code>")
    else:
        await reply.delete()


@Client.on_message(filters.command("gupload"))
async def driveupload(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    new_file = os.path.expanduser(" ".join(message.command[1:])).strip()
    if not new_file:
        await message.reply_text("<b>⚠️ Usage:</b> <code>/gupload [filepath]</code>")
        return
    if not os.path.isfile(new_file):
        await message.reply_text(f"<b>❌ File not found:</b> <code>{html.escape(new_file)}</code>")
        return

    reply = await message.reply_text(f"<b>☁️ Uploading to Google Drive:</b> <code>{html.escape(new_file)}</code>...")
    try:
        u = Uploader()
        await u.upload_to_drive(new_file, message, reply)
    except Exception as e:
        await reply.edit(f"<b>❌ Error while uploading:</b> <code>{html.escape(str(e))}</code>")
    else:
        await reply.delete()


@Client.on_message(filters.command("logs"))
async def logsup(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    file = "VideoEncoder/utils/extras/logs.txt"
    if not os.path.isfile(file):
        await message.reply("<b>ℹ️ Log file not found yet.</b>")
        return
    caption = f"<b>📜 {BOT_NAME} — Bot Logs</b>"
    try:
        await message.reply_document(file, caption=caption)
    except MessageIdInvalid:
        await message.reply("<b>⚠️ Upload cancelled!</b>")
    except Exception as e:
        await message.reply(f"<b>❌ Error:</b> <code>{html.escape(str(e))}</code>")
