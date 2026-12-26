import html
import logging

from pyrogram import filters
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup

from .. import BOT_HANDLE, BOT_NAME, app
from ..utils.database.access_db import db
from ..utils.database.add_user import AddUserToDatabase
from ..utils.helper import check_chat
from ..utils.ui_style import bsc, btn, sc
from ..utils.user_media_prefs import clear_user_thumb_cache, get_user_thumb_path

THUMB_PROMPT_TEXT = "🖼 Send me a photo (as a reply to this message) to set as your custom thumbnail."


@app.on_message(filters.command(["thumb", "setthumb"]))
async def thumb_command(client, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(client, message)
    try:
        user_id = message.from_user.id

        # Allow replying directly to a photo (or image document) with /thumb or /setthumb
        rep = message.reply_to_message
        rep_fid = None
        if rep and rep.photo:
            rep_fid = rep.photo.file_id
        elif rep and rep.document and (getattr(rep.document, "mime_type", "") or "").startswith("image/"):
            rep_fid = rep.document.file_id
        if rep_fid:
            await db.set_thumbnail(user_id, rep_fid)
            clear_user_thumb_cache(user_id)
            await get_user_thumb_path(user_id, custom_thumb=rep_fid)
            await message.reply_text(f"✅ {bsc(f'{BOT_NAME} • CUSTOM THUMBNAIL SAVED!')}")
            return

        thumbnail = await db.get_thumbnail(user_id)
        buttons = [
            [
                btn("🖼 Set / Replace", callback_data="set_thumb", style="success"),
                btn("🗑 Delete", callback_data="del_thumb", style="danger"),
            ],
            [btn("❌ Close", callback_data="closeMeh", style="danger")],
        ]
        if thumbnail:
            await message.reply_photo(
                photo=thumbnail,
                caption=(
                    f"╭── {bsc(f'🖼 {BOT_NAME} • CUSTOM THUMBNAIL')}\n"
                    f"│ ▸ {sc('Status')}: <code>Active</code>\n"
                    f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
                ),
                reply_markup=InlineKeyboardMarkup(buttons),
            )
        else:
            await message.reply_text(
                f"╭── {bsc(f'🖼 {BOT_NAME} • CUSTOM THUMBNAIL')}\n"
                f"│ ▸ {sc('Status')}: <code>Not Set</code>\n"
                f"│ {sc('Tap Set / Replace below or reply to any photo with')} <code>/thumb</code>.\n"
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
                reply_markup=InlineKeyboardMarkup(buttons),
            )
    except Exception as e:
        logging.error(f"Error in thumb_command: {e}")
        await message.reply_text(f"❌ {bsc('ERROR')}: <code>{html.escape(str(e))}</code>")


@app.on_callback_query(filters.regex("^(set_thumb|del_thumb)$"), group=1)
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
            clear_user_thumb_cache(user_id)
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


@app.on_message(filters.photo)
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
            clear_user_thumb_cache(user_id)
            await get_user_thumb_path(user_id, custom_thumb=file_id)
            await message.reply_text(f"✅ {bsc(f'{BOT_NAME} • CUSTOM THUMBNAIL SAVED!')}")

    except Exception as e:
        logging.error(f"Error in save_thumb: {e}")
        await message.reply_text(f"❌ {bsc('ERROR')}: <code>{html.escape(str(e))}</code>")
