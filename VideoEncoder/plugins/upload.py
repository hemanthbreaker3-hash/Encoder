import html
import os
import time

from pyrogram import filters
from pyrogram.errors.exceptions.bad_request_400 import MessageIdInvalid

from .. import BOT_NAME, app, download_dir
from ..utils.encoding import get_duration, get_thumbnail, get_width_height
from ..utils.helper import check_chat
from ..utils.ui_style import bsc, sc
from ..utils.uploads.drive.upload import Uploader
from ..utils.uploads.telegram import upload_doc, upload_video
from ..utils.user_media_prefs import get_user_thumb_path


@app.on_message(filters.command("dupload"))
async def docupload(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    c_time = time.time()
    file = os.path.expanduser(" ".join(message.command[1:])).strip()
    if not file:
        await message.reply(f"⚠️ {bsc('USAGE')}: <code>/dupload [filepath]</code>")
        return
    if not os.path.isfile(file):
        await message.reply(f"❌ {bsc('FILE NOT FOUND')}: <code>{html.escape(file)}</code>")
        return

    reply = await message.reply(f"📤 {bsc('UPLOADING DOCUMENT')}: <code>{html.escape(file)}</code>...")
    filename = os.path.basename(file)

    uid = message.from_user.id if getattr(message, "from_user", None) else message.chat.id
    custom_thumb, _ = await get_user_thumb_path(uid)
    try:
        await upload_doc(message, reply, c_time, filename, file, thumb=custom_thumb)
    except Exception as e:
        await reply.edit(f"❌ {bsc('ERROR WHILE UPLOADING')}: <code>{html.escape(str(e))}</code>")
    else:
        await reply.delete()


@app.on_message(filters.command("vupload"))
async def videoupload(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    c_time = time.time()
    file = os.path.expanduser(" ".join(message.command[1:])).strip()
    if not file:
        await message.reply_text(f"⚠️ {bsc('USAGE')}: <code>/vupload [filepath]</code>")
        return
    if not os.path.isfile(file):
        await message.reply_text(f"❌ {bsc('FILE NOT FOUND')}: <code>{html.escape(file)}</code>")
        return

    filename = os.path.basename(file)
    uid = message.from_user.id if getattr(message, "from_user", None) else message.chat.id
    duration = get_duration(file) or 0
    thumb, thumb_is_cached = await get_user_thumb_path(uid)
    if not thumb:
        thumb = get_thumbnail(file, download_dir, duration / 4 if duration > 0 else 0)
        thumb_is_cached = False
    width, height = get_width_height(file)
    reply = await message.reply_text(f"📤 {bsc('UPLOADING VIDEO')}: <code>{html.escape(file)}</code>...")
    try:
        await upload_video(message, reply, file, filename, c_time, thumb, duration, width, height)
    except Exception as e:
        await reply.edit(f"❌ {bsc('ERROR WHILE UPLOADING')}: <code>{html.escape(str(e))}</code>")
    else:
        await reply.delete()
    finally:
        if thumb and (not thumb_is_cached) and os.path.isfile(thumb):
            try:
                os.remove(thumb)
            except OSError:
                pass


@app.on_message(filters.command("gupload"))
async def driveupload(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    new_file = os.path.expanduser(" ".join(message.command[1:])).strip()
    if not new_file:
        await message.reply_text(f"⚠️ {bsc('USAGE')}: <code>/gupload [filepath]</code>")
        return
    if not os.path.isfile(new_file):
        await message.reply_text(f"❌ {bsc('FILE NOT FOUND')}: <code>{html.escape(new_file)}</code>")
        return

    reply = await message.reply_text(f"☁️ {bsc('UPLOADING TO GOOGLE DRIVE')}: <code>{html.escape(new_file)}</code>...")
    try:
        u = Uploader()
        await u.upload_to_drive(new_file, message, reply)
    except Exception as e:
        await reply.edit(f"❌ {bsc('ERROR WHILE UPLOADING')}: <code>{html.escape(str(e))}</code>")
    else:
        await reply.delete()


@app.on_message(filters.command("logs"))
async def logsup(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    file = "VideoEncoder/utils/extras/logs.txt"
    if not os.path.isfile(file):
        await message.reply(f"ℹ️ {bsc('LOG FILE NOT FOUND YET.')}")
        return
    from .. import memory_file
    from ..utils.log_sanitizer import sanitize_log_text
    with open(file, "r", encoding="utf-8", errors="replace") as lf:
        safe_logs = sanitize_log_text(lf.read())
    doc = memory_file(name="ALONEKINGSTAR_logs.txt", contents=safe_logs, bytes=True)
    caption = f"📜 {bsc(f'{BOT_NAME} • BOT LOGS')} (🔒 {sc('Sanitized')})"
    target_uid = message.from_user.id if message.from_user else message.chat.id
    try:
        await client.send_document(chat_id=target_uid, document=doc, caption=caption)
        if message.chat.id != target_uid:
            await message.reply(f"🔒 {bsc('SANITIZED LOGS SENT TO YOUR DM!')}")
    except MessageIdInvalid:
        await message.reply(f"⚠️ {bsc('UPLOAD CANCELLED!')}")
    except Exception as e:
        await message.reply(f"❌ {bsc('ERROR')}: <code>{html.escape(str(e))}</code>")
