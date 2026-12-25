import os
import time
from os import execl as osexecl, getenv
from subprocess import run as srun
from sys import executable

from psutil import (
    boot_time,
    cpu_count,
    cpu_percent,
    disk_usage,
    net_io_counters,
    swap_memory,
    virtual_memory,
)
from pyrogram import Client, filters
from pyrogram.types import Message

from .. import app, BOT_HANDLE, BOT_NAME, BOT_URL, botStartTime
from ..utils.database.access_db import db
from ..utils.database.add_user import AddUserToDatabase
from ..utils.display_progress import TimeFormatter, humanbytes
from ..utils.helper import check_chat, delete_downloads, start_but

SIZE_UNITS = ["B", "KB", "MB", "GB", "TB", "PB"]


def uptime():
    """Returns bot uptime string."""
    return TimeFormatter(time.time() - botStartTime)


def _bar(percent: float, length: int = 10) -> str:
    filled = max(0, min(length, int(round(percent / (100 / length)))))
    return "█" * filled + "░" * (length - filled)


@app.on_message(filters.command("start"))
async def start_message(client, message):
    c = await check_chat(message, chat="Both")
    if not c:
        uid = message.from_user.id if message.from_user else "Unknown"
        cid = message.chat.id if message.chat else "Unknown"
        await message.reply(
            text=(
                f"<b>🔒 {BOT_NAME} — Access Restricted</b>\n\n"
                f"You are not authorized to use this bot yet.\n"
                f"<b>• Your User ID:</b> <code>{uid}</code>\n"
                f"<b>• Chat ID:</b> <code>{cid}</code>\n\n"
                f"Ask the bot owner to authorize your ID via <code>/panel</code> or <code>/addchat {uid}</code>.\n"
                f"<b>📢 Channel:</b> <a href='{BOT_URL}'>{BOT_HANDLE}</a>"
            ),
            disable_web_page_preview=True,
        )
        return
    await AddUserToDatabase(client, message)
    text = (
        f"<b>⚡ Welcome to {BOT_NAME} Encoder Bot</b>\n\n"
        f"Hello {message.from_user.mention if message.from_user else 'User'}!\n"
        f"I compress, encode, watermark, and remux your videos with precision FFmpeg controls.\n\n"
        f"<b>📌 Quick Actions:</b>\n"
        f"• Reply to a video with <code>/dl</code> to encode\n"
        f"• Reply to a multi-audio video with <code>/af</code> to reorder tracks\n"
        f"• Use <code>/settings</code> to customize codec, CRF, preset &amp; watermark\n"
        f"• Use <code>/panel</code> to manage channels, log channel &amp; branding\n"
        f"• Use <code>/help</code> to view all commands\n\n"
        f"<b>👑 Powered by:</b> <a href='{BOT_URL}'>{BOT_NAME}</a> ({BOT_HANDLE})"
    )
    await message.reply(text=text, disable_web_page_preview=True, reply_markup=start_but)


@app.on_message(filters.command("help"))
async def help_message(client, message):
    c = await check_chat(message, chat="Both")
    if not c:
        uid = message.from_user.id if message.from_user else "Unknown"
        await message.reply(
            text=(
                f"<b>🔒 {BOT_NAME} — Authorized Users Only</b>\n"
                f"Your User ID: <code>{uid}</code>\n"
                f"Ask the owner to add you via <code>/panel</code> or <code>/addchat {uid}</code>."
            ),
            disable_web_page_preview=True,
        )
        return
    await AddUserToDatabase(client, message)
    msg = (
        f"<b>📕 {BOT_NAME} — Commands Guide</b>\n\n"
        f"<b>🎬 Encoding &amp; Media:</b>\n"
        f"• <code>/dl</code> — Encode replied/attached Telegram video\n"
        f"• <code>/af</code> — Interactive audio track reorder &amp; encode\n"
        f"• <code>/ddl [url] | [name]</code> — Encode from Direct Link / GDrive\n"
        f"• <code>/batch [url/reply]</code> — Batch encode archive or folder\n"
        f"• <code>/thumb</code> — View, set, or delete custom thumbnail\n\n"
        f"<b>⚙️ Settings &amp; Monitoring:</b>\n"
        f"• <code>/settings</code> — Open interactive encoding settings\n"
        f"• <code>/vset</code> — View full summary of current settings\n"
        f"• <code>/reset</code> — Reset your settings to defaults\n"
        f"• <code>/status</code> — Live system &amp; active task status\n"
        f"• <code>/queue</code> — Browse queued encoding tasks\n"
        f"• <code>/stats</code> — Detailed server &amp; bot statistics\n\n"
        f"<b>🛡 Sudo Commands:</b>\n"
        f"• <code>/speedtest</code> — Server network speedtest\n"
        f"• <code>/vupload</code> / <code>/dupload</code> / <code>/gupload</code> — Manual uploads\n"
        f"• <code>/clean</code> — Clean temporary download &amp; encode files\n"
        f"• <code>/clear</code> — Purge pending queue tasks\n"
        f"• <code>/logs</code> — Download bot logs\n"
        f"• <code>/exec</code> / <code>/sh</code> — Execute Python / Shell\n"
        f"• <code>/update</code> / <code>/restart</code> — Update or restart bot\n\n"
        f"<b>👑 Owner Commands:</b>\n"
        f"• <code>/panel</code> — Interactive Admin Control Panel (Channels, Log, Branding)\n"
        f"• <code>/addchat</code> / <code>/rmchat</code> — Manage authorized chats\n"
        f"• <code>/addsudo</code> / <code>/rmsudo</code> — Manage sudo users\n\n"
        f"<b>📢 Channel &amp; Support:</b> <a href='{BOT_URL}'>{BOT_HANDLE}</a>"
    )
    await message.reply(text=msg, disable_web_page_preview=True, reply_markup=start_but)


@app.on_message(filters.command("stats"))
async def show_status_count(client, event: Message):
    c = await check_chat(event, chat="Both")
    if not c:
        return
    await AddUserToDatabase(client, event)
    text = await show_status(client)
    await event.reply_text(text, disable_web_page_preview=True, reply_markup=start_but)


async def show_status(_):
    currentTime = TimeFormatter(time.time() - botStartTime)
    osUptime = TimeFormatter(time.time() - boot_time())
    disk_stat = disk_usage("/")
    total = humanbytes(disk_stat.total)
    used = humanbytes(disk_stat.used)
    free = humanbytes(disk_stat.free)
    net = net_io_counters()
    sent = humanbytes(net.bytes_sent)
    recv = humanbytes(net.bytes_recv)
    cpuUsage = cpu_percent(interval=0.5)
    p_core = cpu_count(logical=False) or 0
    t_core = cpu_count(logical=True) or 0
    swap = swap_memory()
    memory = virtual_memory()
    mem_t = humanbytes(memory.total)
    mem_a = humanbytes(memory.available)
    mem_u = humanbytes(memory.used)
    total_users = await db.total_users_count()

    text = (
        f"<b>📊 {BOT_NAME} — System Statistics</b>\n\n"
        f"<b>⏱ Uptime:</b>\n"
        f"• <b>Bot:</b> <code>{currentTime}</code>\n"
        f"• <b>OS:</b> <code>{osUptime}</code>\n\n"
        f"<b>🖥 CPU:</b> <code>{cpuUsage}%</code> [{_bar(cpuUsage)}]\n"
        f"• <b>Cores:</b> <code>{p_core}</code> Physical / <code>{t_core}</code> Logical\n\n"
        f"<b>🧠 RAM:</b> <code>{memory.percent}%</code> [{_bar(memory.percent)}]\n"
        f"• <b>Used:</b> <code>{mem_u}</code> / <code>{mem_t}</code> (Free: <code>{mem_a}</code>)\n"
        f"• <b>Swap Used:</b> <code>{swap.percent}%</code>\n\n"
        f"<b>💾 Disk:</b> <code>{disk_stat.percent}%</code> [{_bar(disk_stat.percent)}]\n"
        f"• <b>Used:</b> <code>{used}</code> / <code>{total}</code> (Free: <code>{free}</code>)\n\n"
        f"<b>🌐 Network:</b> ⬆ <code>{sent}</code> | ⬇ <code>{recv}</code>\n"
        f"<b>👥 Total Users:</b> <code>{total_users}</code>\n\n"
        f"<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
    )
    return text


async def showw_status(_):
    currentTime = TimeFormatter(time.time() - botStartTime)
    disk_stat = disk_usage("/")
    total = humanbytes(disk_stat.total)
    used = humanbytes(disk_stat.used)
    free = humanbytes(disk_stat.free)
    cpuUsage = cpu_percent(interval=0.5)
    mem_p = virtual_memory().percent
    total_users = await db.total_users_count()

    text = (
        f"⚡ {BOT_NAME} Quick Stats\n\n"
        f"Uptime: {currentTime}\n"
        f"CPU: {cpuUsage}% | RAM: {mem_p}%\n"
        f"Disk: {used} / {total} (Free: {free})\n"
        f"Users: {total_users}\n"
        f"Channel: {BOT_HANDLE}"
    )
    return text


@app.on_message(filters.command("clean"))
async def delete_files(_, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    delete_downloads()
    await message.reply_text("<b>🧹 Cleaned all temporary download &amp; encode files!</b>")


@app.on_message(filters.command("restart"))
async def restart_message(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    await AddUserToDatabase(client, message)
    await message.reply_text(f"<b>🔄 Restarting {BOT_NAME} Bot...</b>")
    osexecl(executable, executable, "-m", "VideoEncoder")


@app.on_message(filters.command("update"))
async def update_message(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    await AddUserToDatabase(client, message)
    if not (getenv("UPSTREAM_REPO") or "").strip():
        await message.reply_text(
            "<b>⚠️ UPSTREAM_REPO is not configured.</b>\n"
            "Set <code>UPSTREAM_REPO</code> in your environment or use <code>/restart</code>."
        )
        return
    reply = await message.reply_text("<b>📶 Fetching latest updates...</b>")
    res = srun([executable, "update.py"])
    if res.returncode == 0:
        await reply.edit_text(f"<b>✅ {BOT_NAME} updated! Restarting...</b>")
        osexecl(executable, executable, "-m", "VideoEncoder")
    else:
        await reply.edit_text("<b>❌ Update failed! Check logs for details.</b>")
