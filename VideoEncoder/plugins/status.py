import html
import os
from time import time

from psutil import cpu_percent, disk_usage, net_io_counters, virtual_memory
from pyrogram import filters
from pyrogram.errors import MessageNotModified
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from .. import BOT_HANDLE, BOT_NAME, app, botStartTime, data, download_dir
from ..utils.display_progress import TimeFormatter, humanbytes
from ..utils.helper import check_chat


def get_readable_time(seconds):
    return TimeFormatter(seconds)


def get_readable_file_size(size):
    return humanbytes(size)


def _bar(percent: float, length: int = 8) -> str:
    filled = max(0, min(length, int(round(percent / (100 / length)))))
    return "█" * filled + "░" * (length - filled)


def get_task_info(task_msg):
    user = html.escape(task_msg.from_user.first_name) if task_msg.from_user else "Unknown User"
    user_id = task_msg.from_user.id if task_msg.from_user else 0

    task_type = "Encoding Task"
    filename = "Unknown File"

    text_content = task_msg.text or task_msg.caption
    if text_content:
        parts = text_content.split(None, 1)
        cmd = parts[0].lower()
        if "/dl" in cmd:
            task_type = "Telegram Encode"
        elif "/af" in cmd:
            task_type = "Audio Remux"
        elif "/ddl" in cmd:
            task_type = "Direct Link"
        elif "/batch" in cmd:
            task_type = "Batch Encode"

    media_msg = task_msg
    if not (task_msg.document or task_msg.video) and task_msg.reply_to_message:
        media_msg = task_msg.reply_to_message

    if media_msg.document:
        filename = media_msg.document.file_name or "Document"
    elif media_msg.video:
        filename = media_msg.video.file_name or "Video"
    elif text_content and len(text_content.split(None, 1)) > 1:
        filename = os.path.basename(text_content.split(None, 1)[1].split("|")[0].strip()) or "URL Task"

    filename = html.escape(str(filename))
    return (
        f"<b>{task_type}:</b> <code>{filename}</code>\n"
        f"   └ <b>User:</b> <a href='tg://user?id={user_id}'>{user}</a>"
    )


def _build_status_message():
    count = len(data)
    cpu = cpu_percent()
    mem = virtual_memory().percent
    disk_path = download_dir if os.path.isdir(download_dir) else "/"
    disk = disk_usage(disk_path)
    net = net_io_counters()
    upload_total = humanbytes(net.bytes_sent)
    download_total = humanbytes(net.bytes_recv)
    uptime = get_readable_time(time() - botStartTime)

    msg = (
        f"<b>⚡ {BOT_NAME} — Live Status</b>\n\n"
        f"<b>• CPU:</b> <code>{cpu}%</code> [{_bar(cpu)}]\n"
        f"<b>• RAM:</b> <code>{mem}%</code> [{_bar(mem)}]\n"
        f"<b>• Free Disk:</b> <code>{get_readable_file_size(disk.free)}</code>\n"
        f"<b>• Net:</b> ⬆ <code>{upload_total}</code> | ⬇ <code>{download_total}</code>\n"
        f"<b>• Uptime:</b> <code>{uptime}</code>\n\n"
    )

    if count:
        msg += f"<b>🎬 Active Tasks ({count}):</b>\n"
        for i, task_msg in enumerate(data):
            badge = "🟢" if i == 0 else "⏳"
            msg += f"{badge} <b>{i + 1}.</b> {get_task_info(task_msg)}\n"
    else:
        msg += "<i>😴 No active encoding tasks right now.</i>\n"

    msg += f"\n<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
    buttons = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🔄 Refresh", callback_data="status ref"),
                InlineKeyboardButton("❌ Close", callback_data="closeMeh"),
            ]
        ]
    )
    return msg, buttons


@app.on_message(filters.command("status"))
async def mirror_status(client, message: Message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    msg, buttons = _build_status_message()
    await message.reply(msg, reply_markup=buttons)


@app.on_callback_query(filters.regex("^status"), group=1)
async def status_pages(client, query: CallbackQuery):
    data_split = query.data.split()
    cmd = data_split[1] if len(data_split) > 1 else ""

    if cmd == "ref":
        msg, buttons = _build_status_message()
        try:
            await query.message.edit(text=msg, reply_markup=buttons)
            await query.answer("✅ Status refreshed!")
        except MessageNotModified:
            await query.answer("Already up to date!")
        except Exception as e:
            await query.answer(f"Error: {e}", show_alert=True)
    else:
        await query.answer("Unknown status action.")
