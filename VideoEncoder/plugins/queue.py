import html
import os
from urllib.parse import unquote_plus

from pyrogram import filters
from pyrogram.errors import MessageNotModified
from pyrogram.types import InlineKeyboardMarkup

from .. import BOT_HANDLE, BOT_NAME, app, data
from ..utils.cmd_parser import parse_command_flags
from ..utils.database.add_user import AddUserToDatabase
from ..utils.helper import check_chat
from ..utils.ui_style import bsc, btn, sc


async def get_title(i):
    try:
        msg = data[i]
        if msg.video:
            return msg.video.file_name or "Telegram Video"
        if msg.document:
            return msg.document.file_name or "Telegram Document"
        if msg.reply_to_message:
            if msg.reply_to_message.video:
                return msg.reply_to_message.video.file_name or "Telegram Video"
            if msg.reply_to_message.document:
                return msg.reply_to_message.document.file_name or "Telegram Document"
        parsed = parse_command_flags(msg.text or msg.caption)
        if parsed.get("url"):
            url = parsed["url"]
            return str(unquote_plus(os.path.basename(url.split("?")[0]))) or url
    except Exception:
        pass
    return "Encoding Task"


def build_queue_buttons(pos):
    size = len(data)
    if size <= 1:
        return [
            [btn("📄 1/1 • Active Task", callback_data="queue+-1")],
            [btn("🔄 Refresh", callback_data="queue+0", style="success")],
        ]
    nav = []
    if pos > 0:
        nav.append(btn("⬅️ Prev", callback_data=f"queue+{pos - 1}", style="primary"))
    nav.append(btn(f"📄 {pos + 1}/{size}", callback_data="queue+-1"))
    if pos + 1 < size:
        nav.append(btn("Next ➡️", callback_data=f"queue+{pos + 1}", style="primary"))
    return [
        nav,
        [btn("🔄 Refresh", callback_data=f"queue+{pos}", style="success")],
    ]


async def queue_answer(client, callback_query):
    pos = int(callback_query.data.split("+")[1])
    if pos == -1:
        await callback_query.answer(f"Queue total: {len(data)} task(s).", show_alert=False)
        return
    size = len(data)
    if size == 0:
        await callback_query.answer("Queue is empty.", show_alert=True)
        try:
            await callback_query.edit_message_text(f"🥱 {bsc('NO ACTIVE ENCODES IN QUEUE.')}")
        except MessageNotModified:
            pass
        return
    if pos >= size:
        pos = size - 1
    taskpos = pos + 1
    tasktitle = html.escape(await get_title(pos))
    status_label = f"🟢 {sc('Running')}" if pos == 0 else f"⏳ {sc('Waiting')}"
    try:
        await callback_query.edit_message_text(
            f"╭── {bsc(f'📋 {BOT_NAME} • TASK QUEUE ({taskpos}/{size})')}\n"
            f"│ ▸ {sc('Status')}: {status_label}\n"
            f"│ ▸ {sc('File')}: <code>{tasktitle}</code>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
            reply_markup=InlineKeyboardMarkup(build_queue_buttons(pos)),
        )
    except MessageNotModified:
        pass
    await callback_query.answer()


@app.on_message(filters.command(["queue"]))
async def queue_message(client, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(client, message)
    msg = await message.reply_text(f"🔍 {bsc('CHECKING QUEUE...')}")
    size = len(data)
    if size >= 1:
        tasktitle = html.escape(await get_title(0))
        await msg.edit(
            text=(
                f"╭── {bsc(f'📋 {BOT_NAME} • TASK QUEUE (1/{size})')}\n"
                f"│ ▸ {sc('Status')}: 🟢 {sc('Running')}\n"
                f"│ ▸ {sc('File')}: <code>{tasktitle}</code>\n"
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
            ),
            reply_markup=InlineKeyboardMarkup(build_queue_buttons(0)),
        )
    else:
        await msg.edit(f"🥱 {bsc('NO ACTIVE ENCODES IN QUEUE.')}")


@app.on_message(filters.command("clear"))
async def clear(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    await AddUserToDatabase(client, message)
    if len(data) > 1:
        current = data[0]
        cleared = len(data) - 1
        data.clear()
        data.append(current)
        await message.reply(
            f"🧹 {bsc(f'PURGED {cleared} QUEUED TASK(S)!')} ({sc('Current running task kept.')})"
        )
    elif len(data) == 1:
        await message.reply(f"ℹ️ {bsc('ONLY THE CURRENT RUNNING TASK EXISTS; NO WAITING TASKS TO PURGE.')}")
    else:
        await message.reply(f"🥱 {bsc('NO ACTIVE ENCODES IN QUEUE.')}")
