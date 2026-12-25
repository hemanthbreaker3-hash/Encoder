import logging

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from .. import BOT_NAME
from ..utils.database.access_db import db
from ..utils.database.add_user import AddUserToDatabase
from ..utils.helper import check_chat

THUMB_PROMPT_TEXT = "🖼 Send me a photo (as a reply to this message) to set as your custom thumbnail."


@Client.on_message(filters.command(["thumb", "setthumb"]))
async def thumb_command(client, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(client, message)
    try:
        user_id = message.from_user.id

        # Allow replying directly to a photo with /thumb or /setthumb
        if message.reply_to_message and message.reply_to_message.photo:
            await db.set_thumbnail(user_id, message.reply_to_message.photo.file_id)
            await message.reply_text(f"<b>✅ {BOT_NAME} — Custom thumbnail saved!</b>")
            return

        thumbnail = await db.get_thumbnail(user_id)
        buttons = [
            [
                InlineKeyboardButton("🖼 Set / Replace", callback_data="set_thumb"),
                InlineKeyboardButton("🗑 Delete", callback_data="del_thumb"),
            ],
            [InlineKeyboardButton("❌ Close", callback_data="closeMeh")],
        ]
        if thumbnail:
            await message.reply_photo(
                photo=thumbnail,
                caption=f"<b>🖼 {BOT_NAME} — Current Custom Thumbnail</b>",
                reply_markup=InlineKeyboardMarkup(buttons),
            )
        else:
            await message.reply_text(
                f"<b>🖼 {BOT_NAME} — Custom Thumbnail</b>\n\nYou don't have a custom thumbnail set yet.",
                reply_markup=InlineKeyboardMarkup(buttons),
            )
    except Exception as e:
        logging.error(f"Error in thumb_command: {e}")
        await message.reply_text(f"<b>❌ Error:</b> <code>{e}</code>")


@Client.on_callback_query(filters.regex("^(set_thumb|del_thumb)$"), group=1)
async def cb_handler(client, query: CallbackQuery):
    data = query.data
    user_id = query.from_user.id

    try:
        if data == "set_thumb":
            await query.answer("Send a photo as a reply to the prompt.")
            if query.message.photo:
                await query.message.reply_text(THUMB_PROMPT_TEXT)
            else:
                await query.message.edit_text(THUMB_PROMPT_TEXT)

        elif data == "del_thumb":
            await db.set_thumbnail(user_id, None)
            await query.answer("🗑 Thumbnail deleted!", show_alert=True)
            try:
                await query.message.delete()
            except Exception:
                pass

    except Exception as e:
        logging.error(f"Error in thumbnail cb_handler for {data}: {e}")
        try:
            await query.answer(f"Error: {e}", show_alert=True)
        except Exception:
            pass


@Client.on_message(filters.photo & filters.private)
async def save_thumb(client, message):
    try:
        user_id = message.from_user.id
        file_id = message.photo.file_id

        is_thumb_caption = bool(message.caption and message.caption.strip() in ("/thumb", "/setthumb"))
        is_thumb_reply = bool(
            message.reply_to_message and message.reply_to_message.text == THUMB_PROMPT_TEXT
        )

        if is_thumb_caption or is_thumb_reply:
            c = await check_chat(message, chat="Both")
            if not c:
                return
            await AddUserToDatabase(client, message)
            await db.set_thumbnail(user_id, file_id)
            await message.reply_text(f"<b>✅ {BOT_NAME} — Custom thumbnail saved!</b>")

    except Exception as e:
        logging.error(f"Error in save_thumb: {e}")
        await message.reply_text(f"<b>❌ Error:</b> <code>{e}</code>")
