import html
import os
import time
from os import execl as osexecl
from sys import executable

from pyrogram import Client, filters
from pyrogram.errors import MessageNotModified
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from .. import BOT_HANDLE, BOT_NAME, BOT_URL, LOGGER, app, data, log, owner, sudo_users
from ..utils.database.access_db import db
from ..utils.helper import check_chat, delete_downloads

# Pending admin input state: {user_id: {"action": str, "expires": float, "panel_msg": Message}}
_panel_input_state = {}
_INPUT_TIMEOUT = 90


def _is_owner(user_id: int) -> bool:
    return user_id in owner


async def _is_admin(message_or_cb) -> bool:
    if not message_or_cb or not message_or_cb.from_user:
        return False
    uid = message_or_cb.from_user.id
    if uid in owner or uid in sudo_users:
        return True
    db_sudo = (await db.get_sudo() or "").split()
    return str(uid) in db_sudo


def _update_watermark_ass(wm_text: str):
    ass_path = "VideoEncoder/utils/extras/watermark.ass"
    safe_text = wm_text.replace("\n", " ").strip()
    content = f"""[Script Info]
; {BOT_NAME} Watermark Subtitle Script
; {BOT_URL}
Title: {safe_text}
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.601
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,FOT-RodinMaria Pro B,25,&H00FFFFFF,&H000000FF,&H0013131C,&H00191922,-1,0,0,0,100,100,0,0,1,3.5,1,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:05.00,0:00:15.00,Default,,0,0,0,,{{\\pos(966,96)}}{safe_text}
Dialogue: 0,0:05:10.00,0:05:30.00,Default,,0,0,0,,{{\\pos(966,96)}}{safe_text}
Dialogue: 0,0:09:45.00,0:10:10.00,Default,,0,0,0,,{{\\pos(966,96)}}{safe_text}
Dialogue: 0,0:15:00.00,0:15:20.00,Default,,0,0,0,,{{\\pos(966,96)}}{safe_text}
Dialogue: 0,0:17:20.00,0:18:30.00,Default,,0,0,0,,{{\\pos(966,96)}}{safe_text}
"""
    os.makedirs(os.path.dirname(ass_path), exist_ok=True)
    with open(ass_path, "w", encoding="utf-8") as f:
        f.write(content)


async def _render_main_panel():
    db_log = await db.get_log_channel()
    effective_log = db_log if db_log is not None else log
    channels = await db.get_channels_list()
    auto_fwd = await db.get_auto_forward()
    public_mode = await db.get_public_mode()
    total_users = await db.total_users_count()

    text = (
        f"<b>🎛 {BOT_NAME} — Admin Control Panel</b>\n\n"
        f"<b>• Log Channel:</b> <code>{effective_log if effective_log else 'Not Set (Optional)'}</code>\n"
        f"<b>• Dump Channels:</b> <code>{len(channels)}</code> (Auto-Post: {'✅ ON' if auto_fwd else '❌ OFF'})\n"
        f"<b>• Access Mode:</b> <code>{'🌐 Public' if public_mode else '🔒 Authorized Only'}</code>\n"
        f"<b>• Active Queue:</b> <code>{len(data)}</code> | <b>Users:</b> <code>{total_users}</code>\n\n"
        f"<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
    )
    buttons = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📢 Channels & Log", callback_data="panel:channels"),
                InlineKeyboardButton("👥 Auth & Sudo", callback_data="panel:access"),
            ],
            [
                InlineKeyboardButton("🏷 Branding & WM", callback_data="panel:branding"),
                InlineKeyboardButton("🛠 Bot Controls", callback_data="panel:ops"),
            ],
            [
                InlineKeyboardButton("🔄 Refresh", callback_data="panel:main"),
                InlineKeyboardButton("❌ Close", callback_data="closeMeh"),
            ],
        ]
    )
    return text, buttons


async def _render_channels_panel():
    db_log = await db.get_log_channel()
    effective_log = db_log if db_log is not None else log
    channels = await db.get_channels_list()
    auto_fwd = await db.get_auto_forward()

    ch_lines = []
    for idx, ch in enumerate(channels, start=1):
        title = html.escape(str(ch.get("title") or ch.get("id")))
        ch_lines.append(f"  {idx}. <b>{title}</b> (<code>{ch.get('id')}</code>)")
    ch_block = "\n".join(ch_lines) if ch_lines else "  <i>No dump channels added yet.</i>"

    text = (
        f"<b>📢 {BOT_NAME} — Channels &amp; Log Manager</b>\n\n"
        f"<b>• Log Channel (Optional):</b> <code>{effective_log if effective_log else 'Disabled'}</code>\n"
        f"<b>• Auto-Post Encodes to Channels:</b> {'✅ ON' if auto_fwd else '❌ OFF'}\n\n"
        f"<b>📡 Configured Dump Channels ({len(channels)}):</b>\n{ch_block}\n\n"
        f"<i>Tip: Make sure the bot is an Admin in each channel with Post permission.</i>"
    )
    rows = [
        [
            InlineKeyboardButton("➕ Add Channel", callback_data="panel:add_ch"),
            InlineKeyboardButton("➖ Remove Channel", callback_data="panel:rm_ch"),
        ],
        [
            InlineKeyboardButton("📝 Set Log Channel", callback_data="panel:set_log"),
            InlineKeyboardButton("🗑 Clear Log Channel", callback_data="panel:clr_log"),
        ],
        [
            InlineKeyboardButton(
                f"📤 Auto-Post: {'✅ ON' if auto_fwd else '❌ OFF'}",
                callback_data="panel:toggle_fwd",
            )
        ],
        [
            InlineKeyboardButton("⬅️ Back", callback_data="panel:main"),
            InlineKeyboardButton("❌ Close", callback_data="closeMeh"),
        ],
    ]
    return text, InlineKeyboardMarkup(rows)


async def _render_access_panel():
    public_mode = await db.get_public_mode()
    db_auth = [x for x in (await db.get_chat() or "").split() if x.strip()]
    db_sudo = [x for x in (await db.get_sudo() or "").split() if x.strip()]

    text = (
        f"<b>👥 {BOT_NAME} — Access &amp; Sudo Manager</b>\n\n"
        f"<b>• Public Mode:</b> {'🌐 ON (Anyone can use bot)' if public_mode else '🔒 OFF (Authorized only)'}\n"
        f"<b>• Owners (Env):</b> <code>{', '.join(map(str, owner)) or 'None'}</code>\n"
        f"<b>• Sudo Users (DB):</b> <code>{', '.join(db_sudo) or 'None'}</code>\n"
        f"<b>• Auth Chats (DB):</b> <code>{', '.join(db_auth) or 'None'}</code>\n\n"
        f"<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
    )
    buttons = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    f"🌐 Public Mode: {'✅ ON' if public_mode else '❌ OFF'}",
                    callback_data="panel:toggle_public",
                )
            ],
            [
                InlineKeyboardButton("➕ Add Auth Chat", callback_data="panel:add_auth"),
                InlineKeyboardButton("➖ Remove Auth", callback_data="panel:rm_auth"),
            ],
            [
                InlineKeyboardButton("🛡 Add Sudo", callback_data="panel:add_sudo"),
                InlineKeyboardButton("🗑 Remove Sudo", callback_data="panel:rm_sudo"),
            ],
            [
                InlineKeyboardButton("⬅️ Back", callback_data="panel:main"),
                InlineKeyboardButton("❌ Close", callback_data="closeMeh"),
            ],
        ]
    )
    return text, buttons


async def _render_branding_panel():
    custom_meta = await db.get_custom_metadata() or f"{BOT_NAME} ({BOT_HANDLE})"
    custom_wm = await db.get_custom_watermark() or f"Encoded By {BOT_HANDLE}"

    text = (
        f"<b>🏷 {BOT_NAME} — Branding &amp; Watermark</b>\n\n"
        f"<b>• Metadata Tag:</b> <code>{html.escape(custom_meta)}</code>\n"
        f"<b>• Watermark Text:</b> <code>{html.escape(custom_wm)}</code>\n"
        f"<b>• Official Link:</b> <a href='{BOT_URL}'>{BOT_HANDLE}</a>\n\n"
        f"<i>Changing watermark text automatically updates static &amp; motion watermarks.</i>"
    )
    buttons = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✏️ Edit Metadata", callback_data="panel:edit_meta"),
                InlineKeyboardButton("💧 Edit Watermark", callback_data="panel:edit_wm"),
            ],
            [InlineKeyboardButton("♻️ Reset to ALONEKINGSTAR Defaults", callback_data="panel:reset_brand")],
            [
                InlineKeyboardButton("⬅️ Back", callback_data="panel:main"),
                InlineKeyboardButton("❌ Close", callback_data="closeMeh"),
            ],
        ]
    )
    return text, buttons


async def _render_ops_panel():
    text = (
        f"<b>🛠 {BOT_NAME} — Bot Operations</b>\n\n"
        f"<b>• Active / Queued Tasks:</b> <code>{len(data)}</code>\n"
        f"<b>• Engine:</b> <code>cbgram + cbcrypto</code>\n\n"
        f"Choose an administrative action below:"
    )
    buttons = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🧹 Clean Temp Files", callback_data="panel:clean"),
                InlineKeyboardButton("🗑 Purge Queue", callback_data="panel:purge_q"),
            ],
            [
                InlineKeyboardButton("📜 Send Logs", callback_data="panel:logs"),
                InlineKeyboardButton("🔄 Restart Bot", callback_data="panel:restart"),
            ],
            [
                InlineKeyboardButton("⬅️ Back", callback_data="panel:main"),
                InlineKeyboardButton("❌ Close", callback_data="closeMeh"),
            ],
        ]
    )
    return text, buttons


@Client.on_message(filters.command("panel"))
async def panel_command(client, message: Message):
    if not await _is_admin(message):
        await message.reply_text("<b>🔒 Admin Only:</b> Only Owner or Sudo users can open <code>/panel</code>.")
        return
    text, buttons = await _render_main_panel()
    await message.reply_text(text, disable_web_page_preview=True, reply_markup=buttons)


@app.on_callback_query(filters.regex("^panel:"), group=1)
async def panel_callbacks(client, cb: CallbackQuery):
    if not await _is_admin(cb):
        await cb.answer("🔒 Admin only!", show_alert=True)
        return

    action = cb.data.split(":", 1)[1]
    uid = cb.from_user.id

    try:
        if action == "main":
            _panel_input_state.pop(uid, None)
            text, buttons = await _render_main_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)
            await cb.answer()

        elif action == "channels":
            text, buttons = await _render_channels_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)
            await cb.answer()

        elif action == "access":
            text, buttons = await _render_access_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)
            await cb.answer()

        elif action == "branding":
            text, buttons = await _render_branding_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)
            await cb.answer()

        elif action == "ops":
            text, buttons = await _render_ops_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)
            await cb.answer()

        elif action == "toggle_fwd":
            cur = await db.get_auto_forward()
            await db.set_auto_forward(not cur)
            await cb.answer(f"Auto-Post {'Enabled' if not cur else 'Disabled'}!")
            text, buttons = await _render_channels_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "clr_log":
            await db.set_log_channel(None)
            await cb.answer("🗑 Log channel cleared (optional)!", show_alert=True)
            text, buttons = await _render_channels_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "toggle_public":
            if not _is_owner(uid):
                await cb.answer("👑 Owner only!", show_alert=True)
                return
            cur = await db.get_public_mode()
            await db.set_public_mode(not cur)
            await cb.answer(f"Public Mode {'Enabled' if not cur else 'Disabled'}!")
            text, buttons = await _render_access_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "reset_brand":
            default_meta = f"{BOT_NAME} ({BOT_HANDLE})"
            default_wm = f"Encoded By {BOT_HANDLE}"
            await db.set_custom_metadata(default_meta)
            await db.set_custom_watermark(default_wm)
            _update_watermark_ass(default_wm)
            await cb.answer("♻️ Branding reset to ALONEKINGSTAR defaults!", show_alert=True)
            text, buttons = await _render_branding_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "clean":
            delete_downloads()
            await cb.answer("🧹 Temp downloads & encodes cleaned!", show_alert=True)

        elif action == "purge_q":
            if len(data) > 1:
                current = data[0]
                cleared = len(data) - 1
                data.clear()
                data.append(current)
                await cb.answer(f"🗑 Purged {cleared} waiting task(s)!", show_alert=True)
            else:
                await cb.answer("No waiting tasks to purge.", show_alert=True)
            text, buttons = await _render_ops_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "logs":
            log_path = "VideoEncoder/utils/extras/logs.txt"
            if os.path.isfile(log_path):
                await cb.answer("📜 Sending log file...")
                await cb.message.reply_document(log_path, caption=f"<b>📜 {BOT_NAME} — Bot Logs</b>")
            else:
                await cb.answer("Log file not found yet.", show_alert=True)

        elif action == "restart":
            await cb.answer("🔄 Restarting bot...")
            await cb.message.edit_text(f"<b>🔄 Restarting {BOT_NAME} Bot...</b>")
            osexecl(executable, executable, "-m", "VideoEncoder")

        elif action in (
            "add_ch",
            "rm_ch",
            "set_log",
            "add_auth",
            "rm_auth",
            "add_sudo",
            "rm_sudo",
            "edit_meta",
            "edit_wm",
        ):
            if action in ("add_auth", "rm_auth", "add_sudo", "rm_sudo") and not _is_owner(uid):
                await cb.answer("👑 Owner only!", show_alert=True)
                return

            prompts = {
                "add_ch": "<b>➕ Add Dump Channel</b>\n\nSend the Channel ID (e.g. <code>-1001234567890</code>), <code>@username</code>, or <b>forward a message</b> from that channel.",
                "rm_ch": "<b>➖ Remove Dump Channel</b>\n\nSend the Channel ID (e.g. <code>-1001234567890</code>) to remove.",
                "set_log": "<b>📝 Set Log Channel</b>\n\nSend the Channel ID (e.g. <code>-1001234567890</code>), <code>@username</code>, or <b>forward a message</b> from the channel.",
                "add_auth": "<b>➕ Add Authorized Chat/User</b>\n\nSend the User/Group ID to authorize.",
                "rm_auth": "<b>➖ Remove Authorized Chat/User</b>\n\nSend the User/Group ID to remove.",
                "add_sudo": "<b>🛡 Add Sudo User</b>\n\nSend the Telegram User ID to grant Sudo.",
                "rm_sudo": "<b>🗑 Remove Sudo User</b>\n\nSend the Telegram User ID to revoke Sudo.",
                "edit_meta": "<b>✏️ Edit Metadata Title</b>\n\nSend the new metadata title text (e.g. <code>ALONEKINGSTAR (@ALONEKINGSTARBACKAGAIN)</code>).",
                "edit_wm": "<b>💧 Edit Watermark Text</b>\n\nSend the new watermark text (e.g. <code>Encoded By @ALONEKINGSTARBACKAGAIN</code>).",
            }
            _panel_input_state[uid] = {
                "action": action,
                "expires": time.time() + _INPUT_TIMEOUT,
                "panel_msg": cb.message,
            }
            await cb.message.edit_text(
                prompts[action] + "\n\n<i>Send your reply within 90 seconds, or click Cancel below.</i>",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("❌ Cancel", callback_data="panel:cancel_input")]]
                ),
            )
            await cb.answer()

        elif action == "cancel_input":
            _panel_input_state.pop(uid, None)
            await cb.answer("Cancelled.")
            text, buttons = await _render_main_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

    except MessageNotModified:
        await cb.answer()
    except Exception as e:
        LOGGER.error(f"Panel callback error ({action}): {e}")
        try:
            await cb.answer(f"Error: {e}", show_alert=True)
        except Exception:
            pass


async def _resolve_chat_id_and_title(client: Client, message: Message):
    # Forwarded channel message
    if getattr(message, "forward_from_chat", None):
        chat = message.forward_from_chat
        return int(chat.id), (chat.title or str(chat.id))
    raw = (message.text or "").strip()
    if not raw:
        return None, None
    if raw.startswith("@") or "t.me/" in raw:
        handle = raw.split("t.me/")[-1].strip("/")
        if not handle.startswith("@"):
            handle = "@" + handle
        chat = await client.get_chat(handle)
        return int(chat.id), (chat.title or handle)
    cid = int(raw.split()[0])
    try:
        chat = await client.get_chat(cid)
        return int(chat.id), (chat.title or chat.first_name or str(cid))
    except Exception:
        return cid, str(cid)


@Client.on_message(filters.private & ~filters.command(["start", "help", "panel", "settings", "vset", "reset", "dl", "af", "ddl", "batch", "status", "stats", "queue", "thumb"]), group=2)
async def panel_input_listener(client: Client, message: Message):
    if not message.from_user:
        return
    uid = message.from_user.id
    state = _panel_input_state.get(uid)
    if not state:
        return

    if time.time() > state["expires"]:
        _panel_input_state.pop(uid, None)
        return

    action = state["action"]
    panel_msg = state["panel_msg"]
    _panel_input_state.pop(uid, None)

    try:
        if action == "add_ch":
            cid, title = await _resolve_chat_id_and_title(client, message)
            if cid is None:
                await message.reply_text("<b>❌ Could not parse channel ID.</b>")
                return
            added = await db.add_channel(cid, title)
            await message.reply_text(
                f"<b>{'✅ Channel Added!' if added else 'ℹ️ Channel already exists.'}</b>\n"
                f"<b>• Name:</b> {html.escape(str(title))}\n"
                f"<b>• ID:</b> <code>{cid}</code>"
            )
            text, buttons = await _render_channels_panel()
            await panel_msg.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "rm_ch":
            cid, _ = await _resolve_chat_id_and_title(client, message)
            if cid is None:
                await message.reply_text("<b>❌ Invalid Channel ID.</b>")
                return
            removed = await db.remove_channel(cid)
            await message.reply_text(
                f"<b>{'🗑 Channel Removed!' if removed else 'ℹ️ Channel was not in list.'}</b> (<code>{cid}</code>)"
            )
            text, buttons = await _render_channels_panel()
            await panel_msg.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "set_log":
            cid, title = await _resolve_chat_id_and_title(client, message)
            if cid is None:
                await message.reply_text("<b>❌ Invalid Channel ID.</b>")
                return
            await db.set_log_channel(cid)
            await message.reply_text(
                f"<b>✅ Log Channel Updated!</b>\n<b>• Name:</b> {html.escape(str(title))}\n<b>• ID:</b> <code>{cid}</code>"
            )
            text, buttons = await _render_channels_panel()
            await panel_msg.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action in ("add_auth", "rm_auth", "add_sudo", "rm_sudo"):
            raw = (message.text or "").strip().split()[0]
            tid = int(raw)
            if action == "add_auth":
                lst = [x for x in (await db.get_chat() or "").split() if x.strip()]
                if str(tid) not in lst:
                    lst.append(str(tid))
                    await db.set_chat(" ".join(lst))
                await message.reply_text(f"<b>✅ Authorized Chat/User Added:</b> <code>{tid}</code>")
            elif action == "rm_auth":
                lst = [x for x in (await db.get_chat() or "").split() if x.strip() and x != str(tid)]
                await db.set_chat(" ".join(lst))
                await message.reply_text(f"<b>🗑 Authorized Chat/User Removed:</b> <code>{tid}</code>")
            elif action == "add_sudo":
                lst = [x for x in (await db.get_sudo() or "").split() if x.strip()]
                if str(tid) not in lst:
                    lst.append(str(tid))
                    await db.set_sudo(" ".join(lst))
                await message.reply_text(f"<b>🛡 Sudo User Added:</b> <code>{tid}</code>")
            elif action == "rm_sudo":
                lst = [x for x in (await db.get_sudo() or "").split() if x.strip() and x != str(tid)]
                await db.set_sudo(" ".join(lst))
                await message.reply_text(f"<b>🗑 Sudo User Removed:</b> <code>{tid}</code>")
            text, buttons = await _render_access_panel()
            await panel_msg.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "edit_meta":
            new_meta = (message.text or "").strip()
            if not new_meta:
                await message.reply_text("<b>❌ Metadata text cannot be empty.</b>")
                return
            await db.set_custom_metadata(new_meta)
            await message.reply_text(f"<b>✅ Metadata Title Updated:</b> <code>{html.escape(new_meta)}</code>")
            text, buttons = await _render_branding_panel()
            await panel_msg.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "edit_wm":
            new_wm = (message.text or "").strip()
            if not new_wm:
                await message.reply_text("<b>❌ Watermark text cannot be empty.</b>")
                return
            await db.set_custom_watermark(new_wm)
            _update_watermark_ass(new_wm)
            await message.reply_text(f"<b>✅ Watermark Text Updated:</b> <code>{html.escape(new_wm)}</code>")
            text, buttons = await _render_branding_panel()
            await panel_msg.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

    except Exception as e:
        await message.reply_text(f"<b>❌ Panel action failed:</b> <code>{html.escape(str(e))}</code>")
