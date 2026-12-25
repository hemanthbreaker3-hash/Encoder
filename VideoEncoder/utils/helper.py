import asyncio
import html
import os
import shutil

from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from pySmartDL import SmartDL

from .. import (
    BOT_HANDLE,
    BOT_NAME,
    BOT_URL,
    download_dir,
    encode_dir,
    everyone,
    owner,
    sudo_users,
)
from .database.access_db import db
from .display_progress import progress_for_url
from .encoding import encode, extract_subs
from .uploads import upload_worker

output = InlineKeyboardMarkup(
    [
        [
            InlineKeyboardButton(f"⚡ {BOT_NAME}", url=BOT_URL),
            InlineKeyboardButton("📢 Updates", url=BOT_URL),
        ]
    ]
)

start_but = InlineKeyboardMarkup(
    [
        [
            InlineKeyboardButton("📊 Stats", callback_data="stats"),
            InlineKeyboardButton("⚙️ Settings", callback_data="OpenSettings"),
        ],
        [
            InlineKeyboardButton(f"⚡ {BOT_NAME}", url=BOT_URL),
            InlineKeyboardButton("📢 Channel", url=BOT_URL),
        ],
    ]
)


async def check_chat(message, chat):
    """Authorize user or chat."""
    if not message or not message.chat:
        return None
    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else None

    get_sudo = (await db.get_sudo() or "").split()
    get_auth = (await db.get_chat() or "").split()

    title = None
    if user_id is not None and user_id in owner:
        title = "God"
    elif (user_id is not None and user_id in sudo_users) or chat_id in sudo_users:
        title = "Sudo"
    elif chat_id in everyone or (user_id is not None and user_id in everyone):
        title = "Auth"
    elif (user_id is not None and str(user_id) in get_sudo) or str(chat_id) in get_sudo:
        title = "Sudo"
    elif str(chat_id) in get_auth or (user_id is not None and str(user_id) in get_auth):
        title = "Auth"

    if title == "God":
        return True
    if chat != "Owner":
        if title == "Sudo":
            return True
        if chat == "Both" and title == "Auth":
            return True
    if chat == "Both":
        try:
            if await db.get_public_mode():
                return True
        except Exception:
            pass
    return None


async def handle_url(url, filepath, msg):
    downloader = SmartDL(url, filepath, progress_bar=False, threads=10)
    downloader.start(blocking=False)
    while not downloader.isFinished():
        await progress_for_url(downloader, msg)
        await asyncio.sleep(3)
    if not downloader.isSuccessful():
        raise RuntimeError(f"Download failed: {downloader.get_errors()}")


async def handle_encode(filepath, message, msg, audio_map=None):
    if await db.get_hardsub(message.from_user.id):
        subs = await extract_subs(filepath, msg, message.from_user.id)
        if not subs:
            await msg.edit("<b>⚠️ Could not extract subtitles for hardsubbing.</b>")
            return None

    new_file = await encode(filepath, message, msg, audio_map=audio_map)
    if new_file:
        try:
            await msg.edit(f"<b>✅ {BOT_NAME} — Encoded! Reading metadata &amp; uploading...</b>")
        except Exception:
            pass
        try:
            link = await upload_worker(new_file, message, msg)
            link_text = f"<a href='{link}'>Open File</a>" if link and str(link).startswith("http") else "Uploaded to chat"
            await msg.edit(
                f"<b>✅ {BOT_NAME} — Encode Complete!</b>\n\n"
                f"<b>• Result:</b> {link_text}\n"
                f"<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>",
                disable_web_page_preview=True,
                reply_markup=output,
            )
        except Exception as e:
            await msg.edit(f"<b>❌ Error while uploading:</b> <code>{html.escape(str(e))}</code>")
            link = None

        # Immediate cleanup after upload
        for fpath in (new_file, filepath):
            try:
                if fpath and os.path.isfile(fpath):
                    os.remove(fpath)
            except Exception:
                pass
    else:
        try:
            await msg.edit(f"<b>❌ {BOT_NAME} — Encoding failed or was cancelled.</b>")
        except Exception:
            await message.reply(f"<b>❌ {BOT_NAME} — Encoding failed or was cancelled.</b>")
        try:
            if filepath and os.path.isfile(filepath):
                os.remove(filepath)
        except Exception:
            pass
        link = None

    return link


async def handle_extract(archive):
    path = os.getcwd()
    archive = os.path.join(path, archive) if not os.path.isabs(archive) else archive
    cmd = ["./extract", archive]
    rio = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    await rio.communicate()
    if os.path.isfile(archive):
        os.remove(archive)
    return path


async def get_zip_folder(orig_path: str):
    extensions = (
        ".tar.bz2", ".tar.gz", ".bz2", ".gz", ".tar.xz", ".tar", ".tbz2", ".tgz",
        ".zip", ".7z", ".Z", ".rar", ".iso", ".wim", ".cab", ".apm", ".arj",
        ".chm", ".cpio", ".cramfs", ".deb", ".dmg", ".fat", ".hfs", ".lzh",
        ".lzma", ".lzma2", ".mbr", ".msi", ".mslz", ".nsis", ".ntfs", ".rpm",
        ".squashfs", ".udf", ".vhd", ".xar",
    )
    for ext in extensions:
        if orig_path.endswith(ext):
            return orig_path.rsplit(ext, 1)[0]
    raise IndexError("File format not supported for extraction!")


def delete_downloads():
    for directory in (encode_dir, download_dir):
        if not directory or not os.path.isdir(directory):
            continue
        for fname in os.listdir(directory):
            path = os.path.join(directory, fname)
            try:
                if os.path.isdir(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
            except OSError:
                pass
