import html
import os
from urllib.parse import unquote_plus

from pyrogram import Client, filters
from pyrogram.errors import MessageNotModified
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .. import BOT_NAME, data
from ..utils.database.add_user import AddUserToDatabase
from ..utils.helper import check_chat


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
        if msg.command and len(msg.command) > 1:
            url = msg.command[1]
            return str(unquote_plus(os.path.basename(url))) or url
    except Exception:
        pass
    return "Encoding Task"


def build_queue_buttons(pos):
    size = len(data)
    if size <= 1:
        return [[InlineKeyboardButton(text="• Only Active Task •", callback_data="queue+-1")]]
    if pos <= 0:
        return [[InlineKeyboardButton(text="Next ➡️", callback_data="queue+1")]]
    if pos + 1 < size:
        return [
            [
                InlineKeyboardButton(text="⬅️ Previous", callback_data=f"queue+{pos - 1}"),
                InlineKeyboardButton(text="Next ➡️", callback_data=f"queue+{pos + 1}"),
            ]
        ]
    return [[InlineKeyboardButton(text="⬅️ Previous", callback_data=f"queue+{pos - 1}")]]


async def queue_answer(app, callback_query):
    pos = int(callback_query.data.split("+")[1])
    if pos == -1:
        await callback_query.answer("No other tasks in queue.", show_alert=True)
        return
    size = len(data)
    if size == 0:
        await callback_query.answer("Queue is empty.", show_alert=True)
        try:
            await callback_query.edit_message_text("<b>🥱 No active encodes in queue.</b>")
        except MessageNotModified:
            pass
        return
    if pos >= size:
        pos = size - 1
    taskpos = pos + 1
    tasktitle = html.escape(await get_title(pos))
    status_label = "🟢 Running" if pos == 0 else "⏳ Waiting"
    try:
        await callback_query.edit_message_text(
            f"<b>📋 {BOT_NAME} — Task Queue ({taskpos}/{size})</b>\n\n"
            f"<b>• Status:</b> {status_label}\n"
            f"<b>• File:</b> <code>{tasktitle}</code>",
            reply_markup=InlineKeyboardMarkup(build_queue_buttons(pos)),
        )
    except MessageNotModified:
        pass
    await callback_query.answer()


@Client.on_message(filters.command(["queue"]))
async def queue_message(app, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(app, message)
    msg = await message.reply_text("<b>🔍 Checking queue...</b>")
    size = len(data)
    if size >= 1:
        tasktitle = html.escape(await get_title(0))
        await msg.edit(
            text=(
                f"<b>📋 {BOT_NAME} — Task Queue (1/{size})</b>\n\n"
                f"<b>• Status:</b> 🟢 Running\n"
                f"<b>• File:</b> <code>{tasktitle}</code>"
            ),
            reply_markup=InlineKeyboardMarkup(build_queue_buttons(0)),
        )
    else:
        await msg.edit("<b>🥱 No active encodes in queue.</b>")


@Client.on_message(filters.command("clear"))
async def clear(app, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    await AddUserToDatabase(app, message)
    if len(data) > 1:
        current = data[0]
        cleared = len(data) - 1
        data.clear()
        data.append(current)
        await message.reply(f"<b>🧹 Purged {cleared} queued task(s)!</b> (Current running task kept.)")
    elif len(data) == 1:
        await message.reply("<b>ℹ️ Only the currently running task exists; no waiting tasks to purge.</b>")
    else:
        await message.reply("<b>🥱 No active encodes in queue.</b>")
