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

from .. import BOT_HANDLE, BOT_NAME, BOT_URL, app, botStartTime
from ..utils.database.access_db import db
from ..utils.database.add_user import AddUserToDatabase
from ..utils.display_progress import TimeFormatter, humanbytes
from ..utils.helper import check_chat, delete_downloads, start_but
from ..utils.ui_style import bsc, sc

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
                f"╭── {bsc(f'🔒 {BOT_NAME} • ACCESS RESTRICTED')}\n"
                f"│ {sc('You are not authorized to use this bot yet.')}\n"
                f"│ ▸ {sc('Your User ID')}: <code>{uid}</code>\n"
                f"│ ▸ {sc('Chat ID')}: <code>{cid}</code>\n"
                f"│ {sc('Ask the owner or an admin to add you via')} <code>/panel</code>.\n"
                f"╰── 📢 <a href='{BOT_URL}'>{BOT_HANDLE}</a>"
            ),
            disable_web_page_preview=True,
        )
        return
    await AddUserToDatabase(client, message)
    mention = message.from_user.mention if message.from_user else "User"
    text = (
        f"╭── {bsc(f'✦ WELCOME TO {BOT_NAME} ENCODER ✦')}\n"
        f"│\n"
        f"│ 👋 {sc('Hello')} {mention}!\n"
        f"│ {sc('High-speed FFmpeg compression, encoding, watermarking & remuxing powered by')} <code>cbgram</code>.\n"
        f"│\n"
        f"│ {bsc('◈ QUICK ACTIONS')}\n"
        f"│ ▸ <code>/dl [-en/-cm 480p,720p] [-h.264/-h.265]</code> — {sc('Encode or compress video/URL')}\n"
        f"│ ▸ <code>/en 480p,720p -h.265</code> — {sc('Multi-quality encode (reply or URL)')}\n"
        f"│ ▸ <code>/cm 480p,720p -h.264</code> — {sc('Multi-quality compress (reply or URL)')}\n"
        f"│ ▸ <code>-n custom name.mkv</code> — {sc('Custom output filename & extension')}\n"
        f"│ ▸ <code>/af</code> — {sc('Audio Track Manager (delete, reorder, default, edit)')}\n"
        f"│ ▸ <code>/wr</code> / <code>-wr</code> — {sc('Remove watermarks (visual box, corners, or x:y:w:h)')}\n"
        f"│ ▸ <code>/settings</code> — {sc('Video, Audio, Thumb, Meta, Caption & Backup')}\n"
        f"│ ▸ <code>/status</code> — {sc('Live system & task telemetry')}\n"
        f"│ ▸ <code>/panel</code> — {sc('Admin panel (Channels, Admins, Auth, Broadcast)')}\n"
        f"│ ▸ <code>/help</code> — {sc('Full commands guide')}\n"
        f"│\n"
        f"╰── 👑 {bsc('POWERED BY')}: <a href='{BOT_URL}'>{bsc(BOT_NAME)}</a> ({BOT_HANDLE})"
    )
    await message.reply(text=text, disable_web_page_preview=True, reply_markup=start_but)


@app.on_message(filters.command("help"))
async def help_message(client, message):
    c = await check_chat(message, chat="Both")
    if not c:
        uid = message.from_user.id if message.from_user else "Unknown"
        await message.reply(
            text=(
                f"╭── {bsc(f'🔒 {BOT_NAME} • AUTHORIZED ONLY')}\n"
                f"│ ▸ {sc('Your User ID')}: <code>{uid}</code>\n"
                f"╰── {sc('Ask an admin to authorize you via')} <code>/panel</code>."
            ),
            disable_web_page_preview=True,
        )
        return
    await AddUserToDatabase(client, message)
    msg = (
        f"╭── {bsc(f'✦ {BOT_NAME} • COMMANDS GUIDE ✦')}\n"
        f"│\n"
        f"│ {bsc('🎬 ENCODING & MEDIA')}\n"
        f"│ ▸ <code>/dl</code> — {sc('Encode replied/attached video or URL')}\n"
        f"│ ▸ <code>/en 480p,720p</code> — {sc('Quick multi-quality encode')}\n"
        f"│ ▸ <code>/cm 480p,720p</code> — {sc('Quick multi-quality compress')}\n"
        f"│ ▸ <code>/af</code> — {sc('Interactive audio reorder & encode')}\n"
        f"│ ▸ <code>/ddl [url] | [name]</code> — {sc('Encode Direct Link / GDrive')}\n"
        f"│ ▸ <code>/batch [url/reply]</code> — {sc('Batch encode archive/folder')}\n"
        f"│ ▸ <code>/thumb</code> — {sc('View, set, or delete thumbnail')}\n"
        f"│\n"
        f"│ {bsc('🧰 PRO MEDIA TOOLS (LOSSLESS & FAST)')}\n"
        f"│ ▸ <code>/mediainfo</code> (<code>/mi</code>) — {sc('Full technical MediaInfo + .txt report')}\n"
        f"│ ▸ <code>/trim 00:01:00:500-00:02:30:250</code> — {sc('Lossless trim (supports HH:MM:SS:ms & multi-clip)')}\n"
        f"│ ▸ <code>/sample [sec] [start]</code> — {sc('Zero-download preview video (default 30s)')}\n"
        f"│ ▸ <code>/ss [count|grid]</code> — {sc('Zero-download HD screenshots or 3x3 grid')}\n"
        f"│ ▸ <code>/extract</code> — {sc('Interactive audio & subtitle extractor')}\n"
        f"│ ▸ <code>/rename New Name.mkv</code> — {sc('Exact verbatim lossless remux & rename')}\n"
        f"│ ▸ <code>/merge [url|reply|-n Name.mkv]</code> — {sc('Merge videos, audios, ZIP/RAR or GDrive folder')}\n"
        f"│ ▸ <code>/addsub [lang]</code> — {sc('Lossless soft-mux subtitle track')}\n"
        f"│ ▸ <code>/addaudio [lang]</code> — {sc('Lossless add audio track')}\n"
        f"│\n"
        f"│ {bsc('🏷 UNIVERSAL MULTI-FLAG PIPELINE (COMBINE IN ANY ORDER)')}\n"
        f"│ ▸ <code>-wr [tl|tr|bl|br|x:y:w:h]</code> — {sc('Watermark removal (bare -wr = visual box)')}\n"
        f"│ ▸ <code>-af</code> — {sc('Audio Track Manager (delete/reorder/edit)')}\n"
        f"│ ▸ <code>-trim s1-e1,s2-e2,...</code> — {sc('Single or unlimited multi-clip (HH:MM:SS:ms)')}\n"
        f"│ ▸ <code>-en 480p,720p</code> / <code>-cm 480p,720p</code> — {sc('Encode / Compress qualities')}\n"
        f"│ ▸ <code>-h.264</code> / <code>-h.265</code> • <code>-crf 24</code> • <code>-preset fast</code>\n"
        f"│ ▸ <code>-ext mp4</code> • <code>-nowm</code> • <code>-nometa</code> • <code>-nosub</code> • <code>-mute</code>\n"
        f"│ ▸ <code>-doc</code> / <code>-vid</code> • <code>-n My Video.mkv</code> — {sc('Exact Verbatim Name')}\n"
        f"│\n"
        f"│ {bsc('💡 QUICK EXAMPLES')}\n"
        f"│ ▸ <code>/trim 00:01:20:500-00:02:45:250,00:05:10:000-00:06:30:750</code>\n"
        f"│   <i>{sc('Shows numbered list (1., 2., ...) to rename with extension before upload')}</i>\n"
        f"│ ▸ <code>/dl -af -wr -trim 00:00:30:500-00:05:00:000 -en 720p -n Ep01.mp4</code>\n"
        f"│ ▸ <code>/merge https://drive.google.com/drive/folders/...</code>\n"
        f"│\n"
        f"│ {bsc('⚙️ SETTINGS & MONITORING')}\n"
        f"│ ▸ <code>/settings</code> — {sc('Full interactive settings + Backup/Import')}\n"
        f"│ ▸ <code>/vset</code> — {sc('View full summary of active settings')}\n"
        f"│ ▸ <code>/reset</code> — {sc('Reset your settings to defaults')}\n"
        f"│ ▸ <code>/mytask</code> — {sc('Your live task progress, ETA & totals')}\n"
        f"│ ▸ <code>/status</code> — {sc('Live telemetry & active tasks')}\n"
        f"│ ▸ <code>/queue</code> — {sc('Browse queued encoding tasks')}\n"
        f"│ ▸ <code>/stats</code> — {sc('Detailed server & bot stats')}\n"
        f"│\n"
        f"│ {bsc('🛡 ADMIN & OWNER CONTROLS')}\n"
        f"│ ▸ <code>/panel</code> — {sc('Admin Panel (Channels, Admins, Auth, Broadcast)')}\n"
        f"│ ▸ <code>/addchat</code> / <code>/rmchat</code> — {sc('Manage auth chats')}\n"
        f"│ ▸ <code>/addsudo</code> / <code>/rmsudo</code> — {sc('Manage admins')}\n"
        f"│ ▸ <code>/speedtest</code> • <code>/clean</code> • <code>/clear</code> • <code>/logs</code>\n"
        f"│ ▸ <code>/vupload</code> • <code>/dupload</code> • <code>/gupload</code>\n"
        f"│ ▸ <code>/exec</code> • <code>/sh</code> • <code>/update</code> • <code>/restart</code>\n"
        f"│\n"
        f"╰── 📢 {bsc('CHANNEL')}: <a href='{BOT_URL}'>{BOT_HANDLE}</a>"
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
        f"╭── {bsc(f'✦ {BOT_NAME} • SYSTEM STATISTICS ✦')}\n"
        f"│\n"
        f"│ ▸ {bsc('⏱ Uptime')}: {sc('Bot')} <code>{currentTime}</code>  •  {sc('OS')} <code>{osUptime}</code>\n"
        f"│ ▸ {bsc('🖥 CPU')}: <code>{cpuUsage}%</code> [{_bar(cpuUsage)}] (<code>{p_core}P/{t_core}L</code>)\n"
        f"│ ▸ {bsc('🧠 RAM')}: <code>{memory.percent}%</code> [{_bar(memory.percent)}] (<code>{mem_u}</code> / <code>{mem_t}</code>)\n"
        f"│    └ {sc('Free')}: <code>{mem_a}</code>  •  {sc('Swap')}: <code>{swap.percent}%</code>\n"
        f"│ ▸ {bsc('💾 Disk')}: <code>{disk_stat.percent}%</code> [{_bar(disk_stat.percent)}] (<code>{used}</code> / <code>{total}</code>)\n"
        f"│    └ {sc('Free')}: <code>{free}</code>\n"
        f"│ ▸ {bsc('🌐 Network')}: ⬆ <code>{sent}</code>  |  ⬇ <code>{recv}</code>\n"
        f"│ ▸ {bsc('👥 Users')}: <code>{total_users}</code>\n"
        f"│\n"
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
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
    await message.reply_text(f"🧹 {bsc('CLEANED ALL TEMPORARY DOWNLOAD & ENCODE FILES!')}")


@app.on_message(filters.command("restart"))
async def restart_message(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    await AddUserToDatabase(client, message)
    await message.reply_text(f"🔄 {bsc(f'RESTARTING {BOT_NAME} BOT...')}")
    osexecl(executable, executable, "-m", "VideoEncoder")


@app.on_message(filters.command("update"))
async def update_message(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    await AddUserToDatabase(client, message)
    if not (getenv("UPSTREAM_REPO") or "").strip():
        await message.reply_text(
            f"⚠️ {bsc('UPSTREAM_REPO IS NOT CONFIGURED.')}\n"
            f"{sc('Set')} <code>UPSTREAM_REPO</code> {sc('or use')} <code>/restart</code>."
        )
        return
    reply = await message.reply_text(f"📶 {bsc('FETCHING LATEST UPDATES...')}")
    res = srun([executable, "update.py"])
    if res.returncode == 0:
        await reply.edit_text(f"✅ {bsc(f'{BOT_NAME} UPDATED! RESTARTING...')}")
        osexecl(executable, executable, "-m", "VideoEncoder")
    else:
        await reply.edit_text(f"❌ {bsc('UPDATE FAILED! CHECK LOGS FOR DETAILS.')}")
