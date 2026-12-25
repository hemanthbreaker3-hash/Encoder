import asyncio

from pyrogram import Client, filters

from .. import data
from ..utils.database.add_user import AddUserToDatabase
from ..utils.helper import check_chat
from ..utils.tasks import handle_tasks


@Client.on_message(filters.command("dl"))
async def encode_video(app, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(app, message)

    if not (
        message.reply_to_message
        and (message.reply_to_message.video or message.reply_to_message.document)
    ) and not (message.video or message.document):
        await message.reply(
            "<b>⚠️ No media found!</b>\nPlease reply to a video/document or attach one with <code>/dl</code>."
        )
        return

    data.append(message)
    if len(data) == 1:
        await handle_tasks(message, "tg")
    else:
        await message.reply(f"<b>⏳ Added to Queue</b> — Position: <code>#{len(data)}</code>")
    await asyncio.sleep(1)


@Client.on_message(filters.command("af"))
async def audio_features(app, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(app, message)

    if not (
        message.reply_to_message
        and (message.reply_to_message.video or message.reply_to_message.document)
    ) and not (message.video or message.document):
        await message.reply(
            "<b>⚠️ No media found!</b>\nPlease reply to a multi-audio video/document with <code>/af</code>."
        )
        return

    data.append(message)
    if len(data) == 1:
        await handle_tasks(message, "af")
    else:
        await message.reply(f"<b>⏳ Added to Queue</b> — Position: <code>#{len(data)}</code>")
    await asyncio.sleep(1)


@Client.on_message(filters.command("ddl"))
async def url_encode(app, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(app, message)

    if not message.text or len(message.text.split()) < 2:
        await message.reply_text("<b>⚠️ Usage:</b> <code>/ddl [url] | [optional_filename]</code>")
        return

    data.append(message)
    if len(data) == 1:
        await handle_tasks(message, "url")
    else:
        await message.reply(f"<b>⏳ Added to Queue</b> — Position: <code>#{len(data)}</code>")
    await asyncio.sleep(1)


@Client.on_message(filters.command("batch"))
async def batch_encode(app, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(app, message)

    has_url = bool(message.text and len(message.text.split()) >= 2)
    has_reply_doc = bool(message.reply_to_message and message.reply_to_message.document)
    if not has_url and not has_reply_doc:
        await message.reply_text(
            "<b>⚠️ Usage:</b> <code>/batch [url]</code> or reply to a compressed archive with <code>/batch</code>."
        )
        return

    data.append(message)
    if len(data) == 1:
        await handle_tasks(message, "batch")
    else:
        await message.reply(f"<b>⏳ Added to Queue</b> — Position: <code>#{len(data)}</code>")
    await asyncio.sleep(1)
