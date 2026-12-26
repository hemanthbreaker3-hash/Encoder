import html
import os
from time import time

from psutil import (
    boot_time,
    cpu_count,
    cpu_percent,
    disk_usage,
    net_io_counters,
    swap_memory,
    virtual_memory,
)
from pyrogram import filters
from pyrogram.errors import MessageNotModified
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    Message,
)

from .. import BOT_HANDLE, BOT_NAME, app, botStartTime, data, download_dir, encode_dir, log
from ..utils.database.access_db import db
from ..utils.display_progress import TimeFormatter, humanbytes
from ..utils.helper import check_chat, delete_downloads
from ..utils.ui_style import bsc, btn, sc


def get_readable_time(seconds):
    return TimeFormatter(seconds)


def get_readable_file_size(size):
    return humanbytes(size)


def _bar(percent: float, length: int = 10) -> str:
    filled = max(0, min(length, int(round(percent / (100 / length)))))
    return "█" * filled + "░" * (length - filled)


def _dir_size(path: str) -> int:
    total = 0
    if not path or not os.path.isdir(path):
        return 0
    for root, _, files in os.walk(path):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root, fn))
            except OSError:
                pass
    return total


async def _get_task_info(task_msg):
    user = html.escape(task_msg.from_user.first_name) if task_msg.from_user else "Unknown User"
    user_id = task_msg.from_user.id if task_msg.from_user else 0

    task_type = "Encoding Task"
    filename = "Unknown File"
    file_size = ""

    text_content = task_msg.text or task_msg.caption
    if text_content:
        parts = text_content.split(None, 1)
        cmd = parts[0].lower()
        if "/dl" in cmd:
            task_type = "Telegram Encode"
        elif cmd.startswith(("/en", "/encode")):
            task_type = "Quick Encode"
        elif cmd.startswith(("/cm", "/compress")):
            task_type = "Quick Compress"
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
        if getattr(media_msg.document, "file_size", None):
            file_size = f" ({humanbytes(media_msg.document.file_size)})"
    elif media_msg.video:
        filename = media_msg.video.file_name or "Video"
        if getattr(media_msg.video, "file_size", None):
            file_size = f" ({humanbytes(media_msg.video.file_size)})"
    elif text_content and len(text_content.split(None, 1)) > 1:
        filename = os.path.basename(text_content.split(None, 1)[1].split("|")[0].strip()) or "URL Task"

    preset_info = ""
    if user_id:
        try:
            codec = "H.265" if (await db.get_hevc(user_id)) else "H.264"
            res = await db.get_resolution(user_id)
            res_lbl = "Source" if res == "OG" else f"{res}p"
            crf = await db.get_crf(user_id)
            preset_info = f" • <code>{codec} | {res_lbl} | CRF {crf}</code>"
        except Exception:
            pass

    filename = html.escape(str(filename))
    return (
        f"{bsc(task_type)}: <code>{filename}</code>{file_size}\n"
        f"│    └ {sc('User')}: <a href='tg://user?id={user_id}'>{user}</a>{preset_info}"
    )


async def _build_status_message():
    count = len(data)
    cpu = cpu_percent(interval=0.2)
    p_cores = cpu_count(logical=False) or 0
    l_cores = cpu_count(logical=True) or 0
    mem = virtual_memory()
    swap = swap_memory()
    disk_path = download_dir if os.path.isdir(download_dir) else "/"
    disk = disk_usage(disk_path)
    net = net_io_counters()
    upload_total = humanbytes(net.bytes_sent)
    download_total = humanbytes(net.bytes_recv)
    bot_up = get_readable_time(time() - botStartTime)
    os_up = get_readable_time(time() - boot_time())
    temp_used = humanbytes(_dir_size(download_dir) + _dir_size(encode_dir))

    try:
        total_users = await db.total_users_count()
        channels = await db.get_channels_list()
        db_log = await db.get_log_channel()
        eff_log = db_log if db_log is not None else log
        public_mode = await db.get_public_mode()
    except Exception:
        total_users = 0
        channels = []
        eff_log = log
        public_mode = False

    msg = (
        f"╭── {bsc(f'✦ {BOT_NAME} • LIVE SYSTEM STATUS ✦')}\n"
        f"│\n"
        f"│ {bsc('🖥 SYSTEM TELEMETRY')}\n"
        f"│ ▸ {sc('CPU')}: <code>{cpu}%</code> [{_bar(cpu)}] (<code>{p_cores}P/{l_cores}L</code>)\n"
        f"│ ▸ {sc('RAM')}: <code>{mem.percent}%</code> [{_bar(mem.percent)}] "
        f"(<code>{humanbytes(mem.used)}</code> / <code>{humanbytes(mem.total)}</code>)\n"
        f"│ ▸ {sc('Swap')}: <code>{swap.percent}%</code>  •  {sc('Temp')}: <code>{temp_used}</code>\n"
        f"│ ▸ {sc('Disk')}: <code>{disk.percent}%</code> [{_bar(disk.percent)}] "
        f"({sc('Free')}: <code>{get_readable_file_size(disk.free)}</code>)\n"
        f"│ ▸ {sc('Net')}: ⬆ <code>{upload_total}</code>  |  ⬇ <code>{download_total}</code>\n"
        f"│ ▸ {sc('Uptime')}: {sc('Bot')} <code>{bot_up}</code>  •  {sc('OS')} <code>{os_up}</code>\n"
        f"│\n"
        f"│ {bsc('🤖 BOT & ENGINE')}\n"
        f"│ ▸ {sc('Engine')}: <code>cbgram + cbcrypto</code>  •  {sc('Users')}: <code>{total_users}</code>\n"
        f"│ ▸ {sc('Mode')}: <code>{'Public' if public_mode else 'Authorized'}</code>  •  "
        f"{sc('Channels')}: <code>{len(channels)}</code>  •  {sc('Log')}: <code>{'Set' if eff_log else 'Off'}</code>\n"
        f"│\n"
    )

    if count:
        msg += f"│ {bsc(f'🎬 ACTIVE & QUEUED TASKS ({count})')}\n"
        for i, task_msg in enumerate(data[:8]):
            badge = "🟢" if i == 0 else f"⏳ #{i + 1}"
            info = await _get_task_info(task_msg)
            msg += f"│ {badge} {info}\n"
        if count > 8:
            msg += f"│ <i>... {sc(f'and {count - 8} more task(s) waiting in queue')}</i>\n"
    else:
        msg += f"│ {bsc('🎬 TASKS')}: <i>😴 {sc('Idle — no active encoding tasks right now')}</i>\n"

    msg += f"│\n╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
    buttons = InlineKeyboardMarkup(
        [
            [
                btn("🔄 Refresh", callback_data="status ref"),
                btn("⚙️ Settings", callback_data="OpenSettings"),
            ],
            [
                btn("🧹 Clean Temp", callback_data="status clean"),
                btn("✖️ Close", callback_data="closeMeh"),
            ],
        ]
    )
    return msg, buttons


@app.on_message(filters.command("status"))
async def mirror_status(client, message: Message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    msg, buttons = await _build_status_message()
    await message.reply(msg, disable_web_page_preview=True, reply_markup=buttons)


@app.on_callback_query(filters.regex("^status"), group=1)
async def status_pages(client, query: CallbackQuery):
    data_split = query.data.split()
    cmd = data_split[1] if len(data_split) > 1 else ""

    if cmd == "ref":
        msg, buttons = await _build_status_message()
        try:
            await query.message.edit(text=msg, disable_web_page_preview=True, reply_markup=buttons)
            await query.answer("✅ Status refreshed!")
        except MessageNotModified:
            await query.answer("Already up to date!")
        except Exception as e:
            await query.answer(f"Error: {e}", show_alert=True)

    elif cmd == "clean":
        from .panel import _is_admin
        if not await _is_admin(query):
            await query.answer("🔒 Admin only!", show_alert=True)
            return
        delete_downloads()
        await query.answer("🧹 Temp downloads & encodes cleaned!", show_alert=True)
        msg, buttons = await _build_status_message()
        try:
            await query.message.edit(text=msg, disable_web_page_preview=True, reply_markup=buttons)
        except MessageNotModified:
            pass
    else:
        await query.answer("Unknown status action.")
