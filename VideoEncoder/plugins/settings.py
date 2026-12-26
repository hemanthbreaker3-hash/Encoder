import base64
import html
import json
import os
import time

from pyrogram import Client, filters
from pyrogram.errors import MessageNotModified
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    Message,
)

from .. import BOT_HANDLE, BOT_NAME, LOGGER, app, download_dir, memory_file, owner, sudo_users
from ..utils.database.access_db import db
from ..utils.database.add_user import AddUserToDatabase
from ..utils.helper import check_chat, output
from ..utils.audio_lang import format_lang_label, normalize_iso_lang
from ..utils.settings import CaptionFontSettings, DefaultAudioLangSettings, OpenSettings, UserCustomSettings, _collect_user_summary
from ..utils.ui_style import bsc, btn, sc
from ..utils.user_media_prefs import clear_user_thumb_cache, get_user_thumb_path

# Pending per-user settings input state keyed by (chat_id, user_id)
_user_set_state = {}
_USET_TIMEOUT = 120


async def _is_backup_admin(uid: int) -> bool:
    """Only bot OWNER can export/import global panel preferences (never credentials)."""
    return uid in owner


@app.on_message(filters.command("reset"))
async def reset(bot: Client, update: Message):
    c = await check_chat(update, chat="Both")
    if not c:
        return
    await db.delete_user(update.from_user.id)
    await db.add_user(update.from_user.id)
    await update.reply(
        text=f"✦ {bsc(f'{BOT_NAME} • SETTINGS RESET TO DEFAULTS!')}",
        reply_markup=output,
    )


@app.on_message(filters.command("settings"))
async def settings_handler(bot: Client, event: Message):
    c = await check_chat(event, chat="Both")
    if not c:
        return
    await AddUserToDatabase(bot, event)
    editable = await event.reply_text(f"⚙️ {bsc('LOADING SETTINGS PANEL...')}")
    await OpenSettings(editable, user_id=event.from_user.id)


@app.on_callback_query(filters.regex("^uset:"), group=1)
async def user_settings_callbacks(client: Client, cb: CallbackQuery):
    uid = cb.from_user.id
    key = (cb.message.chat.id, uid)
    action = cb.data.split(":", 1)[1]

    try:
        if action == "menu":
            _user_set_state.pop(key, None)
            await UserCustomSettings(cb.message, user_id=uid)
            await cb.answer()

        elif action == "cap_font":
            _user_set_state.pop(key, None)
            await CaptionFontSettings(cb.message, user_id=uid)
            await cb.answer()

        elif action == "def_alang":
            _user_set_state.pop(key, None)
            await DefaultAudioLangSettings(cb.message, user_id=uid)
            await cb.answer()

        elif action.startswith("set_def_alang:"):
            code = normalize_iso_lang(action.split(":", 1)[1])
            await db.set_default_audio_lang(uid, code)
            await cb.answer(f"✅ Default Audio Language set: {(code or 'Off').upper()}")
            await DefaultAudioLangSettings(cb.message, user_id=uid)

        elif action == "clear_def_alang":
            await db.set_default_audio_lang(uid, None)
            await cb.answer("🚫 Default Audio Language disabled.")
            await DefaultAudioLangSettings(cb.message, user_id=uid)

        elif action == "set_def_alang_custom":
            _user_set_state[key] = {
                "action": "set_def_alang_custom",
                "expires": time.time() + _USET_TIMEOUT,
                "msg": cb.message,
            }
            await cb.message.edit_text(
                f"╭── {bsc('🌐 SET CUSTOM DEFAULT AUDIO LANGUAGE')}\n"
                f"│ {sc('Send a 3-letter ISO code or language name (example:')} <code>tel</code>, <code>hin</code>, <code>tam</code>, <code>eng</code>, <code>jpn</code>, <code>Telugu</code>{sc(').')}\n"
                f"╰── <i>{sc(f'Send your reply within {_USET_TIMEOUT}s or tap Cancel')}</i>",
                disable_web_page_preview=True,
                reply_markup=InlineKeyboardMarkup([[btn("✖️ Cancel", callback_data="uset:def_alang")]]),
            )
            await cb.answer()

        elif action == "toggle_cap_bold":
            cur = (await db.get_caption_bold(uid)) is True
            await db.set_caption_bold(uid, not cur)
            await cb.answer(
                "✅ Bold Caption Enabled!" if not cur else "🔤 Bold Caption Disabled (Normal)",
                show_alert=False,
            )
            await CaptionFontSettings(cb.message, user_id=uid)

        elif action == "reset":
            _user_set_state.pop(key, None)
            await db.delete_user(uid)
            await db.add_user(uid)
            await cb.answer("♻️ Your settings have been reset to defaults!", show_alert=True)
            await OpenSettings(cb.message, user_id=uid)

        elif action == "backup":
            await cb.answer("📤 Exporting full backup (all settings + thumbnail)...")
            thumb_id = await db.get_thumbnail(uid)
            thumb_b64 = None
            thumb_ext = "jpg"
            thumb_kb = 0.0
            thumb_status = "Not Set (Auto Frame)"

            if thumb_id:
                thumb_tmp = None
                try:
                    os.makedirs(download_dir, exist_ok=True)
                    thumb_tmp = await client.download_media(
                        thumb_id,
                        file_name=os.path.join(download_dir, f"thumb_bak_{uid}_{int(time.time())}.jpg"),
                    )
                    if thumb_tmp and os.path.isfile(thumb_tmp):
                        with open(thumb_tmp, "rb") as tf:
                            raw_bytes = tf.read()
                        if raw_bytes:
                            thumb_b64 = base64.b64encode(raw_bytes).decode("ascii")
                            _, ext = os.path.splitext(thumb_tmp)
                            thumb_ext = (ext.lstrip(".") or "jpg").lower()
                            thumb_kb = len(raw_bytes) / 1024.0
                            thumb_status = f"Embedded Image + ID ({thumb_kb:.1f} KB)"
                        else:
                            thumb_status = "File ID Only (Empty Image)"
                    else:
                        thumb_status = "File ID Only"
                except Exception as te:
                    LOGGER.warning(f"Backup thumbnail download failed for {uid}: {te}")
                    thumb_status = "File ID Only (Download Unavailable)"
                finally:
                    if thumb_tmp and os.path.isfile(thumb_tmp):
                        try:
                            os.remove(thumb_tmp)
                        except OSError:
                            pass

            is_admin = await _is_backup_admin(uid)
            payload = await db.export_user_settings(
                uid,
                thumbnail_b64=thumb_b64,
                thumbnail_ext=thumb_ext,
                include_panel=is_admin,
            )
            raw_json = json.dumps(payload, indent=2, ensure_ascii=False)
            fname = f"{BOT_NAME}_settings_{uid}.json"
            doc_file = memory_file(name=fname, contents=raw_json, bytes=True)
            cap_bold_lbl = "Bold" if payload["settings"].get("caption_bold") else "Normal"
            panel_line = (
                f"│ ▸ {sc('Panel Config')}: <code>Included ({len(payload['panel_config'])} global items)</code>\n"
                if is_admin and payload.get("panel_config")
                else ""
            )
            backup_caption = (
                f"╭── {bsc(f'✦ {BOT_NAME} • SECURE SETTINGS BACKUP ✦')}\n"
                f"│ ▸ {sc('File')}: <code>{fname}</code>\n"
                f"│ ▸ {sc('Settings')}: <code>{len(payload['settings'])}/{len(db.BACKUP_FIELDS)}</code> ({sc('All Exported')})\n"
                f"│ ▸ {sc('Thumbnail')}: <code>{thumb_status}</code>\n"
                f"│ ▸ {sc('Caption Font')}: <code>{cap_bold_lbl}</code>\n"
                f"{panel_line}"
                f"│ ▸ {sc('Security')}: <code>🔒 Credentials Excluded (100% Safe)</code>\n"
                f"│ ▸ {sc('Restore')}: {sc('Open')} <code>/settings</code> → <b>{sc('Import Settings')}</b>\n"
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
            )
            # Security: ALWAYS deliver backup files strictly to the user's Private DM (never post in groups)
            try:
                await client.send_document(
                    chat_id=uid,
                    document=doc_file,
                    caption=backup_caption,
                )
                if cb.message.chat.id != uid:
                    await cb.message.reply_text(
                        f"🔒 {bsc('SECURE BACKUP SENT TO YOUR DM!')} ({sc('Credentials excluded')})"
                    )
            except Exception:
                await cb.message.reply_text(
                    f"🔒 {bsc('FOR YOUR SECURITY, BACKUPS ARE SENT TO PRIVATE DM ONLY.')}\n"
                    f"▸ {sc('Please start the bot in DM first, then tap Backup Settings again.')}"
                )

        elif action == "view_thumb":
            thumb_id = await db.get_thumbnail(uid)
            if thumb_id:
                await cb.answer("🖼 Sending your custom thumbnail...")
                await cb.message.reply_photo(
                    photo=thumb_id,
                    caption=f"🖼 {bsc('YOUR ACTIVE CUSTOM THUMBNAIL')}\n<i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
                )
            else:
                await cb.answer("No custom thumbnail set yet.", show_alert=True)

        elif action == "del_thumb":
            await db.set_thumbnail(uid, None)
            clear_user_thumb_cache(uid)
            await cb.answer("🗑 Custom thumbnail deleted!", show_alert=True)
            await UserCustomSettings(cb.message, user_id=uid)

        elif action == "del_meta":
            await db.set_user_metadata(uid, None)
            await cb.answer("🗑 Manual metadata cleared (reverted to default).", show_alert=True)
            await UserCustomSettings(cb.message, user_id=uid)

        elif action == "del_cap":
            await db.set_user_caption(uid, None)
            await cb.answer("🗑 Custom caption cleared (reverted to filename).", show_alert=True)
            await UserCustomSettings(cb.message, user_id=uid)

        elif action == "del_wm":
            await db.set_user_watermark(uid, None)
            await cb.answer("🗑 Manual watermark cleared (reverted to default).", show_alert=True)
            await UserCustomSettings(cb.message, user_id=uid)

        elif action in ("set_thumb", "set_meta", "set_cap", "set_wm", "import"):
            prompts = {
                "set_thumb": (
                    f"╭── {bsc('🖼 SET CUSTOM THUMBNAIL')}\n"
                    f"│ {sc('Send any photo now to save it as your personal upload thumbnail.')}"
                ),
                "set_meta": (
                    f"╭── {bsc('🏷 SET MANUAL METADATA')}\n"
                    f"│ {sc('Send your custom FFmpeg metadata tag:')}\n"
                    f"│ <i>{sc('Example')}:</i> <code>Encoded By {BOT_HANDLE}</code>"
                ),
                "set_cap": (
                    f"╭── {bsc('📝 SET CUSTOM UPLOAD CAPTION')}\n"
                    f"│ {sc('Send your custom caption text (HTML supported).')}\n"
                    f"│ {bsc('◈ Variables')}: <code>{{filename}}</code> • <code>{{size}}</code> • <code>{{duration}}</code>\n"
                    f"│ <code>{{resolution}}</code> • <code>{{codec}}</code> • <code>{{brand}}</code>\n"
                    f"│ <code>{{languages}}</code> (English) • <code>{{languagesn}}</code> (Native)"
                ),
                "set_wm": (
                    f"╭── {bsc('💧 SET MANUAL WATERMARK TEXT')}\n"
                    f"│ {sc('Send your custom watermark text:')}\n"
                    f"│ <i>{sc('Example')}:</i> <code>{BOT_HANDLE}</code>"
                ),
                "import": (
                    f"╭── {bsc('📥 IMPORT FULL SETTINGS BACKUP')}\n"
                    f"│ {sc('Send your exported')} <code>.json</code> {sc('settings backup file now.')}\n"
                    f"│ {sc('All encode & compress settings, custom thumbnail image, caption font, metadata & watermark will be restored.')}"
                ),
            }
            _user_set_state[key] = {
                "action": action,
                "expires": time.time() + _USET_TIMEOUT,
                "msg": cb.message,
            }
            cancel_cb = "uset:cancel_main" if action == "import" else "uset:cancel"
            await cb.message.edit_text(
                prompts[action] + f"\n╰── <i>{sc(f'Send your reply within {_USET_TIMEOUT}s or tap Cancel')}</i>",
                disable_web_page_preview=True,
                reply_markup=InlineKeyboardMarkup([[btn("✖️ Cancel", callback_data=cancel_cb)]]),
            )
            await cb.answer()

        elif action == "cancel":
            _user_set_state.pop(key, None)
            await cb.answer("Cancelled.")
            await UserCustomSettings(cb.message, user_id=uid)

        elif action == "cancel_main":
            _user_set_state.pop(key, None)
            await cb.answer("Cancelled.")
            await OpenSettings(cb.message, user_id=uid)

    except MessageNotModified:
        await cb.answer()
    except Exception as e:
        LOGGER.error(f"User settings callback error ({action}): {e}")
        try:
            await cb.answer(f"Error: {e}", show_alert=True)
        except Exception:
            pass


@app.on_message(filters.incoming, group=3)
async def user_settings_input_listener(client: Client, message: Message):
    if not message.from_user or not message.chat:
        return
    uid = message.from_user.id
    key = (message.chat.id, uid)
    state = _user_set_state.get(key)
    if not state:
        return

    if time.time() > state["expires"]:
        _user_set_state.pop(key, None)
        return

    action = state["action"]
    if message.text and message.text.startswith("/"):
        return

    panel_msg = state["msg"]
    _user_set_state.pop(key, None)

    try:
        if action == "set_thumb":
            if not message.photo:
                await message.reply_text(f"❌ {bsc('PLEASE SEND A PHOTO TO SET YOUR THUMBNAIL.')}")
                return
            await db.set_thumbnail(uid, message.photo.file_id)
            clear_user_thumb_cache(uid)
            await get_user_thumb_path(uid, custom_thumb=message.photo.file_id)
            await message.reply_text(f"✅ {bsc('PERSONAL THUMBNAIL SAVED!')}")
            await UserCustomSettings(panel_msg, user_id=uid)

        elif action == "set_meta":
            val = (message.text or "").strip()
            if not val:
                await message.reply_text(f"❌ {bsc('METADATA TEXT CANNOT BE EMPTY.')}")
                return
            await db.set_user_metadata(uid, val)
            await db.set_metadata_w(uid, True)
            await message.reply_text(f"✅ {bsc('MANUAL METADATA SAVED')}: <code>{html.escape(val)}</code>")
            await UserCustomSettings(panel_msg, user_id=uid)

        elif action == "set_cap":
            val = (message.text or "").strip()
            if not val:
                await message.reply_text(f"❌ {bsc('CAPTION TEXT CANNOT BE EMPTY.')}")
                return
            await db.set_user_caption(uid, val)
            await message.reply_text(f"✅ {bsc('CUSTOM UPLOAD CAPTION SAVED!')}")
            await UserCustomSettings(panel_msg, user_id=uid)

        elif action == "set_def_alang_custom":
            if not message.text:
                await message.reply_text(f"❌ {bsc('PLEASE SEND A 3-LETTER ISO CODE (E.G. TEL, HIN, ENG).')}")
                return
            code = normalize_iso_lang(message.text.strip())
            if not code:
                await message.reply_text(
                    f"❌ {bsc('INVALID LANGUAGE CODE.')} {sc('Send a 3-letter ISO code like')} <code>tel</code>, <code>hin</code>, <code>tam</code>, <code>eng</code>, <code>jpn</code>."
                )
                return
            await db.set_default_audio_lang(uid, code)
            _user_set_state.pop(key, None)
            await message.reply_text(
                f"✅ {bsc('DEFAULT AUDIO LANGUAGE SAVED')}: <code>{html.escape(format_lang_label(code))}</code>"
            )
            await DefaultAudioLangSettings(panel_msg, user_id=uid)

        elif action == "set_wm":
            val = (message.text or "").strip()
            if not val:
                await message.reply_text(f"❌ {bsc('WATERMARK TEXT CANNOT BE EMPTY.')}")
                return
            await db.set_user_watermark(uid, val)
            await message.reply_text(f"✅ {bsc('MANUAL WATERMARK SAVED')}: <code>{html.escape(val)}</code>")
            await UserCustomSettings(panel_msg, user_id=uid)

        elif action == "import":
            if not message.document:
                await message.reply_text(f"❌ {bsc('PLEASE UPLOAD A .JSON SETTINGS BACKUP FILE.')}")
                return
            if (message.document.file_size or 0) > 5 * 1024 * 1024:
                await message.reply_text(f"❌ {bsc('BACKUP FILE TOO LARGE (MAX 5 MB).')}")
                return
            os.makedirs(download_dir, exist_ok=True)
            tmp_path = await client.download_media(
                message.document,
                file_name=os.path.join(download_dir, f"import_{uid}_{int(time.time())}.json"),
            )
            thumb_tmp = None
            try:
                with open(tmp_path, "r", encoding="utf-8") as f:
                    payload = json.load(f)

                raw_settings = payload.get("settings", payload) if isinstance(payload, dict) else {}
                thumb_block = payload.get("thumbnail_data") if isinstance(payload, dict) else None
                thumb_b64 = None
                thumb_ext = "jpg"
                if isinstance(thumb_block, dict) and thumb_block.get("data"):
                    thumb_b64 = thumb_block.get("data")
                    thumb_ext = (thumb_block.get("ext") or "jpg").lstrip(".").lower()
                elif isinstance(payload, dict) and payload.get("thumbnail_b64"):
                    thumb_b64 = payload.get("thumbnail_b64")

                saved_thumb_id = raw_settings.get("thumbnail") if isinstance(raw_settings, dict) else None
                resolved_thumb_id = None
                has_resolved_thumb = False
                thumb_status = "Not Set (Auto Frame)"

                if thumb_b64:
                    try:
                        img_bytes = base64.b64decode(thumb_b64)
                        if img_bytes:
                            safe_ext = thumb_ext if thumb_ext in ("jpg", "jpeg", "png", "webp") else "jpg"
                            thumb_tmp = os.path.join(
                                download_dir, f"thumb_imp_{uid}_{int(time.time())}.{safe_ext}"
                            )
                            with open(thumb_tmp, "wb") as tf:
                                tf.write(img_bytes)
                            sent_thumb = await client.send_photo(
                                chat_id=message.chat.id,
                                photo=thumb_tmp,
                                caption=(
                                    f"🖼 {bsc('CUSTOM THUMBNAIL RESTORED FROM BACKUP')}\n"
                                    f"<i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
                                ),
                            )
                            if sent_thumb and sent_thumb.photo and sent_thumb.photo.file_id:
                                resolved_thumb_id = sent_thumb.photo.file_id
                                has_resolved_thumb = True
                                thumb_status = "Restored from Embedded Image ✅"
                    except Exception as te:
                        LOGGER.warning(f"Embedded thumbnail restore failed for {uid}: {te}")

                if not has_resolved_thumb:
                    if saved_thumb_id:
                        resolved_thumb_id = str(saved_thumb_id).strip() or None
                        has_resolved_thumb = True
                        thumb_status = "Restored (Telegram File ID)" if resolved_thumb_id else "Not Set (Auto Frame)"
                    else:
                        resolved_thumb_id = None
                        has_resolved_thumb = True
                        thumb_status = "Not Set (Auto Frame)"

                is_admin = await _is_backup_admin(uid)
                result = await db.import_user_settings(
                    uid,
                    payload,
                    allow_panel=is_admin,
                    resolved_thumbnail_id=resolved_thumb_id,
                    has_resolved_thumbnail=has_resolved_thumb,
                )
                cap_bold_lbl = "Bold" if result["caption_bold"] else "Normal"
                panel_line = (
                    f"│ ▸ {sc('Panel Config')}: <code>{result['panel_restored']} global items restored</code>\n"
                    if result["panel_restored"] > 0
                    else ""
                )
                await message.reply_text(
                    f"╭── {bsc('📥 FULL SETTINGS IMPORTED SUCCESSFULLY!')}\n"
                    f"│ ▸ {sc('Restored')}: <code>{result['restored_count']}/{result['total_fields']}</code> ({sc('All Fields')})\n"
                    f"│ ▸ {sc('Thumbnail')}: <code>{thumb_status}</code>\n"
                    f"│ ▸ {sc('Caption Font')}: <code>{cap_bold_lbl}</code>\n"
                    f"{panel_line}"
                    f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
                )
                await OpenSettings(panel_msg, user_id=uid)
            finally:
                for p in (tmp_path, thumb_tmp):
                    if p and os.path.isfile(p):
                        try:
                            os.remove(p)
                        except OSError:
                            pass

    except Exception as e:
        await message.reply_text(f"❌ {bsc('FAILED TO PROCESS SETTING')}: <code>{html.escape(str(e))}</code>")


@app.on_message(filters.command("vset"))
async def settings_viewer(bot: Client, event: Message):
    c = await check_chat(event, chat="Both")
    if not c:
        return
    await AddUserToDatabase(bot, event)

    if event.reply_to_message and event.reply_to_message.from_user:
        user_id = event.reply_to_message.from_user.id
    elif len(event.command) == 1:
        user_id = event.from_user.id
    else:
        try:
            user_id = int(event.command[1])
        except ValueError:
            await event.reply_text(f"❌ {bsc('INVALID USER ID.')}\n{sc('Usage')}: <code>/vset [user_id]</code>")
            return

    s = await _collect_user_summary(user_id)
    thumb_lbl = "Custom Set" if s["thumb"] else "Auto Frame"
    meta_lbl = html.escape(s["effective_meta"]) if s["meta_on"] else "Disabled"
    cap_lbl = html.escape(s["user_caption"]) if s["user_caption"] else "Default (Filename)"
    wm_lbl = html.escape(s["effective_wm"])

    vset = (
        f"╭── {bsc(f'✦ {BOT_NAME} • FULL ENCODE & COMPRESS SETTINGS ✦')}\n"
        f"│\n"
        f"│ {bsc('🎬 ENCODE SETTINGS (-en)')}\n"
        f"│ ▸ {sc('Format')}: <code>{s['extensions']}</code>  •  {sc('Quality')}: <code>{s['resolution']}</code>\n"
        f"│ ▸ {sc('Codec')}: <code>{s['codec']}</code>  •  {sc('Bits')}: <code>{s['bits']}</code>\n"
        f"│ ▸ {sc('Preset')}: <code>{s['preset']}</code>  •  {sc('CRF')}: <code>{s['crf']}</code>\n"
        f"│ ▸ {sc('Tune')}: <code>{s['tune']}</code>  •  {sc('Aspect')}: <code>{s['aspect']}</code>\n"
        f"│ ▸ {sc('FPS')}: <code>{s['frame']}</code>  •  {sc('Reframe')}: <code>{s['reframe']}</code>  •  {sc('CABAC')}: {'✅' if s['cabac'] else '✖️'}\n"
        f"│ ▸ {sc('Audio')}: <code>{s['audio']}</code> • <code>{s['channels']}</code> • <code>{s['bitrate']}</code> • <code>{s['sample']}</code>\n"
        f"│\n"
        f"│ {bsc('🗜 COMPRESS SETTINGS (-cm)')}\n"
        f"│ ▸ {sc('Format')}: <code>{s['cm_extensions']}</code>  •  {sc('Quality')}: <code>{s['cm_resolution']}</code>\n"
        f"│ ▸ {sc('Codec')}: <code>{s['cm_codec']}</code>  •  {sc('Bits')}: <code>{s['cm_bits']}</code>\n"
        f"│ ▸ {sc('Preset')}: <code>{s['cm_preset']}</code>  •  {sc('CRF')}: <code>{s['cm_crf']}</code>\n"
        f"│ ▸ {sc('Audio')}: <code>{s['cm_audio']}</code>  •  {sc('Bitrate')}: <code>{s['cm_bitrate']}</code>\n"
        f"│\n"
        f"│ {bsc('✨ SUBTITLES • BRANDING • CUSTOM')}\n"
        f"│ ▸ {sc('Hardsub')}: {'✅' if s['hardsub'] else '✖️'}  •  {sc('Softsubs')}: {'✅' if s['softsub'] else '✖️'}\n"
        f"│ ▸ {sc('Thumbnail')}: <code>{thumb_lbl}</code>\n"
        f"│ ▸ {sc('Metadata')}: <code>{meta_lbl}</code>\n"
        f"│ ▸ {sc('Watermark')}: {sc('Static')} {'✅' if s['static_wm'] else '✖️'} | {sc('Motion')} {'✅' if s['motion_wm'] else '✖️'} (<code>{wm_lbl}</code>, {s['opacity']}%)\n"
        f"│ ▸ {sc('Caption')}: <code>{cap_lbl}</code>\n"
        f"│ ▸ {sc('Default Audio Lang')}: <code>{html.escape(format_lang_label(s['default_audio_lang']))}</code>\n"
        f"│\n"
        f"│ {bsc('📤 UPLOAD TARGET')}\n"
        f"│ ▸ {sc('Destination')}: <code>{'Google Drive' if s['drive'] else 'Telegram'}</code>  •  {sc('Mode')}: <code>{'Document' if s['doc'] else 'Video'}</code>\n"
        f"│\n"
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
    )
    await event.reply_text(vset, reply_markup=output)
