import asyncio
import html
import os
import re
import time
from os import execl as osexecl
from sys import executable

from pyrogram import Client, enums, filters
from pyrogram.errors import FloodWait, MessageNotModified
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from .. import (
    BOT_HANDLE,
    BOT_NAME,
    BOT_URL,
    LOGGER,
    app,
    data,
    download_dir,
    everyone,
    log,
    owner,
    sudo_users,
)
from ..utils.database.access_db import db
from ..utils.helper import delete_downloads
import pickle
import shutil
from ..utils.ui_style import bsc, btn, sc
from ..utils.uploads.drive import TOKEN_PICKLE_PATH, DriveAPI, has_token_pickle
from ..utils.user_session import get_session_info, start_user_session, stop_user_session

# Pending admin input state keyed by (chat_id, user_id) so /panel works in BOTH DMs and Groups
_panel_input_state = {}
_INPUT_TIMEOUT = 120
_PAGE_SIZE = 6


def _is_owner(user_id: int) -> bool:
    return user_id in owner


async def _is_admin(message_or_cb) -> bool:
    if not message_or_cb or not message_or_cb.from_user:
        return False
    uid = message_or_cb.from_user.id
    if uid in owner or uid in sudo_users:
        return True
    db_sudo = [x for x in (await db.get_sudo() or "").replace(",", " ").split() if x.strip()]
    return str(uid) in db_sudo


async def _has_log_or_dump_channel() -> tuple[bool, int | None, int]:
    db_log = await db.get_log_channel()
    effective_log = db_log if db_log is not None else log
    channels = await db.get_channels_list()
    return bool(effective_log or channels), effective_log, len(channels)


def _parse_id_list(raw: str) -> list:
    if not raw:
        return []
    seen = []
    for tok in str(raw).replace(",", " ").split():
        tok = tok.strip()
        if tok and tok not in seen:
            seen.append(tok)
    return seen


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


# ==============================================================================
# Panel Renderers
# ==============================================================================

async def _render_main_panel():
    db_log = await db.get_log_channel()
    effective_log = db_log if db_log is not None else log
    channels = await db.get_channels_list()
    auto_fwd = await db.get_auto_forward()
    public_mode = await db.get_public_mode()
    db_sudo = _parse_id_list(await db.get_sudo())
    db_auth = _parse_id_list(await db.get_chat())
    total_users = await db.total_users_count()
    sess = await get_session_info()
    if sess.get("active"):
        sess_lbl = f"✅ Active ({sess.get('max_gb', 2)}GB • @{sess.get('username') or sess.get('id')})"
    elif sess.get("has_saved"):
        sess_lbl = "⚠️ Saved (Disconnected)"
    else:
        sess_lbl = "Not Set (2GB Bot Limit)"

    text = (
        f"╭── {bsc(f'🎛 {BOT_NAME} • ADMIN CONTROL PANEL')}\n"
        f"│ ▸ {sc('Log Channel')}: <code>{effective_log if effective_log else 'Not Set'}</code>\n"
        f"│ ▸ {sc('Dump Channels')}: <code>{len(channels)}</code> ({sc('Auto-Post')}: {'✅ ON' if auto_fwd else '❌ OFF'})\n"
        f"│ ▸ {sc('User Session (4GB)')}: <code>{sess_lbl}</code>\n"
        f"│ ▸ {sc('Admins (DB / Env)')}: <code>{len(db_sudo)}</code> / <code>{len(sudo_users)}</code> (+ {len(owner)} {sc('Owner')})\n"
        f"│ ▸ {sc('Auth Chats (DB / Env)')}: <code>{len(db_auth)}</code> / <code>{len(everyone)}</code>\n"
        f"│ ▸ {sc('Access Mode')}: <code>{'🌐 Public' if public_mode else '🔒 Authorized Only'}</code>\n"
        f"│ ▸ {sc('Active Queue')}: <code>{len(data)}</code>  •  {sc('Users')}: <code>{total_users}</code>\n"
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
    )
    buttons = InlineKeyboardMarkup(
        [
            [
                btn("📢 Channels & Log", callback_data="panel:channels:0"),
                btn("🛡 Admins Manager", callback_data="panel:admins:0"),
            ],
            [
                btn("💬 Auth Chats", callback_data="panel:auths:0"),
                btn("🏷 Branding & WM", callback_data="panel:branding"),
            ],
            [
                btn("🔑 User Session (4GB)", callback_data="panel:session", style="success" if sess.get("active") else "primary"),
                btn("📁 GDrive Token", callback_data="panel:gdrive", style="success" if has_token_pickle() else "primary"),
            ],
            [
                btn("🛠 Bot Controls", callback_data="panel:ops"),
            ],
            [
                btn(
                    f"🌐 Public: {'✅ ON' if public_mode else '❌ OFF'}",
                    callback_data="panel:toggle_public",
                ),
                btn("🔄 Refresh", callback_data="panel:main"),
            ],
            [
                btn("❌ Close", callback_data="closeMeh"),
            ],
        ]
    )
    return text, buttons


async def _render_session_panel():
    has_ch, eff_log, dump_cnt = await _has_log_or_dump_channel()
    sess = await get_session_info()
    if sess.get("active"):
        status_str = "✅ Connected & Ready"
        acct_str = f"{html.escape(str(sess.get('name') or ''))} (@{sess.get('username') or 'no_username'}) [<code>{sess.get('id')}</code>]"
        prem_str = "⭐ Telegram Premium (Up to 4GB Max-Speed)" if sess.get("is_premium") else "Standard Account (2GB Limit)"
    elif sess.get("has_saved"):
        status_str = f"⚠️ Saved but Offline ({html.escape(str(sess.get('error') or 'Tap Test to connect'))})"
        acct_str = "Not connected"
        prem_str = "Unknown"
    else:
        status_str = "❌ Not Configured"
        acct_str = "None"
        prem_str = "2GB Bot Limit Active"

    ch_line = (
        f"✅ Ready (Log: <code>{eff_log or 'None'}</code> • Dump: <code>{dump_cnt}</code>)"
        if has_ch
        else "❌ NOT CONFIGURED (Required before using Session!)"
    )

    text = (
        f"╭── {bsc(f'🔑 {BOT_NAME} • USER SESSION (4GB)')}\n"
        f"│ ▸ {sc('Status')}: <code>{status_str}</code>\n"
        f"│ ▸ {sc('Account')}: {acct_str}\n"
        f"│ ▸ {sc('Upload Tier')}: <code>{prem_str}</code>\n"
        f"│ ▸ {sc('Log / Dump Channel')}: {ch_line}\n"
        f"│\n"
        f"│ {bsc('🚀 >2GB MAX-SPEED PIPELINE')}\n"
        f"│ 1. {sc('Uploads >2GB via cbgram User Session to Log / Dump Channel')}\n"
        f"│ 2. {sc('Bot instantly copies file to User DM & other Dump Channels')}\n"
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
    )
    buttons = InlineKeyboardMarkup(
        [
            [
                btn("➕ Set / Update Session String", callback_data="panel:set_session", style="success"),
            ],
            [
                btn("🧪 Test / Reconnect", callback_data="panel:test_session", style="primary"),
                btn("🗑 Clear Session", callback_data="panel:clear_session", style="danger"),
            ],
            [btn("🔙 Back to Panel", callback_data="panel:main")],
        ]
    )
    return text, buttons


async def _render_gdrive_panel():
    exists = has_token_pickle()
    if exists:
        sz = os.path.getsize(TOKEN_PICKLE_PATH)
        status_str = f"✅ Active (token.pickle • {sz / 1024:.1f} KB)"
        detail = "Ready for Google Drive file & folder downloads (/ddl, /batch, /merge)."
        try:
            with open(TOKEN_PICKLE_PATH, "rb") as tf:
                creds = pickle.load(tf)
            if getattr(creds, "valid", False):
                auth_state = "✅ Valid OAuth Credentials"
            elif getattr(creds, "refresh_token", None):
                auth_state = "🔄 Refreshable (Auto-Refreshes on Use)"
            else:
                auth_state = "⚠️ Expired (Please Re-Upload)"
        except Exception:
            auth_state = "⚠️ Unreadable Pickle (Please Re-Upload)"
    else:
        status_str = "❌ Not Configured"
        auth_state = "No token.pickle uploaded"
        detail = "Upload your Google Drive token.pickle (Owner Private DM only) to download Drive files & folders."

    text = (
        f"╭── {bsc(f'📁 {BOT_NAME} • GOOGLE DRIVE TOKEN')}\n"
        f"│ ▸ {sc('Status')}: <code>{status_str}</code>\n"
        f"│ ▸ {sc('Auth State')}: <code>{auth_state}</code>\n"
        f"│ ▸ {sc('Scope')}: {sc(detail)}\n"
        f"│\n"
        f"│ 🛡 <i>{sc('Security: Stored locally with 0600 permissions, never exported in backups or logs.')}</i>\n"
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
    )
    buttons = InlineKeyboardMarkup(
        [
            [btn("📤 Upload / Set token.pickle", callback_data="panel:set_gdrive", style="success")],
            [
                btn("🧪 Test Drive Auth", callback_data="panel:test_gdrive", style="primary"),
                btn("🗑 Delete token.pickle", callback_data="panel:del_gdrive", style="danger"),
            ],
            [btn("🔙 Back to Panel", callback_data="panel:main")],
        ]
    )
    return text, buttons


async def _render_channels_panel(page: int = 0):
    db_log = await db.get_log_channel()
    effective_log = db_log if db_log is not None else log
    channels = await db.get_channels_list()
    auto_fwd = await db.get_auto_forward()

    total_pages = max(1, (len(channels) + _PAGE_SIZE - 1) // _PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = channels[page * _PAGE_SIZE : (page + 1) * _PAGE_SIZE]

    ch_lines = []
    for idx, ch in enumerate(chunk, start=page * _PAGE_SIZE + 1):
        title = html.escape(str(ch.get("title") or ch.get("id")))
        ch_lines.append(f"  {idx}. <b>{title}</b> (<code>{ch.get('id')}</code>)")
    ch_block = "\n".join(ch_lines) if ch_lines else "  <i>No dump channels added yet.</i>"

    text = (
        f"<b>📢 {BOT_NAME} — Channels &amp; Log Manager</b>\n\n"
        f"<b>• Log Channel (Optional):</b> <code>{effective_log if effective_log else 'Disabled'}</code>\n"
        f"<b>• Auto-Post Encodes:</b> {'✅ ON' if auto_fwd else '❌ OFF'}\n\n"
        f"<b>📡 Dump Channels ({len(channels)}) — Page {page + 1}/{total_pages}:</b>\n{ch_block}\n\n"
        f"<i>Click any channel button below to remove it, or add unlimited channels.</i>"
    )

    rows = [
        [
            btn("➕ Add Channel", callback_data="panel:add_ch"),
            btn("➖ Remove by ID", callback_data="panel:rm_ch"),
        ],
        [
            btn("📝 Set Log Channel", callback_data="panel:set_log"),
            btn("🗑 Clear Log", callback_data="panel:clr_log"),
        ],
        [
            btn(
                f"📤 Auto-Post: {'✅ ON' if auto_fwd else '❌ OFF'}",
                callback_data=f"panel:toggle_fwd:{page}",
            )
        ],
    ]

    # One-click delete buttons for channels on current page (2 per row)
    del_row = []
    for ch in chunk:
        cid = ch.get("id")
        label = str(ch.get("title") or cid)[:18]
        del_row.append(btn(f"🗑 {label}", callback_data=f"panel:del_ch:{cid}:{page}"))
        if len(del_row) == 2:
            rows.append(del_row)
            del_row = []
    if del_row:
        rows.append(del_row)

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(btn("◀️ Prev", callback_data=f"panel:channels:{page - 1}"))
        nav.append(btn(f"{page + 1}/{total_pages}", callback_data="panel:noop"))
        if page < total_pages - 1:
            nav.append(btn("Next ▶️", callback_data=f"panel:channels:{page + 1}"))
        rows.append(nav)

    rows.append(
        [
            btn("⬅️ Back", callback_data="panel:main"),
            btn("❌ Close", callback_data="closeMeh"),
        ]
    )
    return text, InlineKeyboardMarkup(rows)


async def _render_admins_panel(page: int = 0):
    db_sudo = _parse_id_list(await db.get_sudo())
    total_pages = max(1, (len(db_sudo) + _PAGE_SIZE - 1) // _PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = db_sudo[page * _PAGE_SIZE : (page + 1) * _PAGE_SIZE]

    admin_lines = [
        f"  {idx}. <code>{uid}</code>"
        for idx, uid in enumerate(chunk, start=page * _PAGE_SIZE + 1)
    ]
    admin_block = "\n".join(admin_lines) if admin_lines else "  <i>No DB admins added yet.</i>"

    text = (
        f"<b>🛡 {BOT_NAME} — Admins Manager</b>\n\n"
        f"<b>• Owners (Protected):</b> <code>{', '.join(map(str, owner)) or 'None'}</code>\n"
        f"<b>• Env Sudo Admins:</b> <code>{', '.join(map(str, sudo_users)) or 'None'}</code>\n\n"
        f"<b>👑 DB Admins ({len(db_sudo)}) — Page {page + 1}/{total_pages}:</b>\n{admin_block}\n\n"
        f"<i>Add unlimited admins (single/multiple IDs, @username, or forward a message). Click any ID button to delete.</i>"
    )

    rows = [
        [
            btn("➕ Add Admin(s)", callback_data="panel:add_sudo"),
            btn("➖ Remove by ID", callback_data="panel:rm_sudo"),
        ],
    ]

    # One-click delete buttons for DB admins on current page (2 per row)
    del_row = []
    for uid in chunk:
        del_row.append(btn(f"🗑 {uid}", callback_data=f"panel:del_sudo:{uid}:{page}"))
        if len(del_row) == 2:
            rows.append(del_row)
            del_row = []
    if del_row:
        rows.append(del_row)

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(btn("◀️ Prev", callback_data=f"panel:admins:{page - 1}"))
        nav.append(btn(f"{page + 1}/{total_pages}", callback_data="panel:noop"))
        if page < total_pages - 1:
            nav.append(btn("Next ▶️", callback_data=f"panel:admins:{page + 1}"))
        rows.append(nav)

    if db_sudo:
        rows.append([btn("🔥 Clear All DB Admins", callback_data="panel:clear_all_sudo")])

    rows.append(
        [
            btn("⬅️ Back", callback_data="panel:main"),
            btn("❌ Close", callback_data="closeMeh"),
        ]
    )
    return text, InlineKeyboardMarkup(rows)


async def _render_auths_panel(page: int = 0):
    public_mode = await db.get_public_mode()
    db_auth = _parse_id_list(await db.get_chat())
    total_pages = max(1, (len(db_auth) + _PAGE_SIZE - 1) // _PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = db_auth[page * _PAGE_SIZE : (page + 1) * _PAGE_SIZE]

    auth_lines = [
        f"  {idx}. <code>{cid}</code>"
        for idx, cid in enumerate(chunk, start=page * _PAGE_SIZE + 1)
    ]
    auth_block = "\n".join(auth_lines) if auth_lines else "  <i>No DB authorized chats/users yet.</i>"

    text = (
        f"<b>💬 {BOT_NAME} — Authorized Chats &amp; Users</b>\n\n"
        f"<b>• Public Mode:</b> {'🌐 ON (Everyone allowed)' if public_mode else '🔒 OFF (Authorized only)'}\n"
        f"<b>• Env Auth Chats:</b> <code>{', '.join(map(str, everyone)) or 'None'}</code>\n\n"
        f"<b>✅ DB Auth Chats/Users ({len(db_auth)}) — Page {page + 1}/{total_pages}:</b>\n{auth_block}\n\n"
        f"<i>Add unlimited chats/users (single/multiple IDs, @username, or forward a message). Click any ID button to delete.</i>"
    )

    rows = [
        [
            btn("➕ Add Auth Chat(s)", callback_data="panel:add_auth"),
            btn("➖ Remove by ID", callback_data="panel:rm_auth"),
        ],
        [
            btn("📌 Authorize This Chat", callback_data="panel:auth_this_chat"),
            btn(
                f"🌐 Public: {'✅ ON' if public_mode else '❌ OFF'}",
                callback_data=f"panel:toggle_public_auth:{page}",
            ),
        ],
    ]

    # One-click delete buttons for DB auth chats on current page (2 per row)
    del_row = []
    for cid in chunk:
        del_row.append(btn(f"🗑 {cid}", callback_data=f"panel:del_auth:{cid}:{page}"))
        if len(del_row) == 2:
            rows.append(del_row)
            del_row = []
    if del_row:
        rows.append(del_row)

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(btn("◀️ Prev", callback_data=f"panel:auths:{page - 1}"))
        nav.append(btn(f"{page + 1}/{total_pages}", callback_data="panel:noop"))
        if page < total_pages - 1:
            nav.append(btn("Next ▶️", callback_data=f"panel:auths:{page + 1}"))
        rows.append(nav)

    if db_auth:
        rows.append([btn("🔥 Clear All DB Auth Chats", callback_data="panel:clear_all_auth")])

    rows.append(
        [
            btn("⬅️ Back", callback_data="panel:main"),
            btn("❌ Close", callback_data="closeMeh"),
        ]
    )
    return text, InlineKeyboardMarkup(rows)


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
                btn("✏️ Edit Metadata", callback_data="panel:edit_meta"),
                btn("💧 Edit Watermark", callback_data="panel:edit_wm"),
            ],
            [btn("♻️ Reset to ALONEKINGSTAR Defaults", callback_data="panel:reset_brand")],
            [
                btn("⬅️ Back", callback_data="panel:main"),
                btn("❌ Close", callback_data="closeMeh"),
            ],
        ]
    )
    return text, buttons


async def _render_ops_panel():
    total_users = await db.total_users_count()
    text = (
        f"<b>🛠 {BOT_NAME} — Bot Operations</b>\n\n"
        f"<b>• Active / Queued Tasks:</b> <code>{len(data)}</code>\n"
        f"<b>• Registered Users:</b> <code>{total_users}</code>\n"
        f"<b>• Engine:</b> <code>cbgram + cbcrypto</code>\n\n"
        f"Choose an administrative action below:"
    )
    buttons = InlineKeyboardMarkup(
        [
            [
                btn("📣 Broadcast", callback_data="panel:broadcast"),
                btn("📜 Send Logs", callback_data="panel:logs"),
            ],
            [
                btn("🧹 Clean Temp Files", callback_data="panel:clean"),
                btn("🗑 Purge Queue", callback_data="panel:purge_q"),
            ],
            [
                btn("🔄 Restart Bot", callback_data="panel:restart"),
            ],
            [
                btn("⬅️ Back", callback_data="panel:main"),
                btn("❌ Close", callback_data="closeMeh"),
            ],
        ]
    )
    return text, buttons


# ==============================================================================
# Command & Callback Handlers
# ==============================================================================

@app.on_message(filters.command("panel"))
async def panel_command(client, message: Message):
    if not await _is_admin(message):
        uid = message.from_user.id if message.from_user else "Unknown"
        await message.reply_text(
            f"<b>🔒 Admin Only:</b> Only Owner or Admins can open <code>/panel</code>.\n"
            f"<b>• Your ID:</b> <code>{uid}</code>"
        )
        return
    text, buttons = await _render_main_panel()
    await message.reply_text(text, disable_web_page_preview=True, reply_markup=buttons)


@app.on_callback_query(filters.regex("^panel:"), group=1)
async def panel_callbacks(client, cb: CallbackQuery):
    if not await _is_admin(cb):
        await cb.answer("🔒 Admin only!", show_alert=True)
        return

    parts = cb.data.split(":")
    action = parts[1] if len(parts) > 1 else "main"
    uid = cb.from_user.id
    cid_key = (cb.message.chat.id, uid)

    try:
        if action == "noop":
            await cb.answer()

        elif action == "main":
            _panel_input_state.pop(cid_key, None)
            text, buttons = await _render_main_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)
            await cb.answer()

        elif action == "channels":
            page = int(parts[2]) if len(parts) > 2 else 0
            text, buttons = await _render_channels_panel(page)
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)
            await cb.answer()

        elif action == "admins":
            page = int(parts[2]) if len(parts) > 2 else 0
            text, buttons = await _render_admins_panel(page)
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)
            await cb.answer()

        elif action in ("auths", "access"):
            page = int(parts[2]) if len(parts) > 2 else 0
            text, buttons = await _render_auths_panel(page)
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

        elif action == "session":
            text, buttons = await _render_session_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)
            await cb.answer()

        elif action == "set_session":
            has_ch, _, _ = await _has_log_or_dump_channel()
            if not has_ch:
                await cb.answer("❌ Log Channel or Dump Channel is not configured!", show_alert=True)
                await cb.message.edit_text(
                    f"╭── {bsc('❌ LOG / DUMP CHANNEL NOT CONFIGURED')}\n"
                    f"│ {sc('You cannot set or use User Session (4GB) until a Log Channel or Dump Channel is configured.')}\n"
                    f"│ {sc('Configure a Log or Dump Channel first, then come back here.')}\n"
                    f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
                    reply_markup=InlineKeyboardMarkup([
                        [btn("📢 Open Channels & Log", callback_data="panel:channels:0", style="success")],
                        [btn("🔙 Back", callback_data="panel:session")],
                    ]),
                )
                return
            _panel_input_state[cid_key] = {
                "action": "set_session",
                "expires": time.time() + _INPUT_TIMEOUT,
                "panel_msg": cb.message,
            }
            await cb.message.edit_text(
                f"<b>🔑 Set User Session String (Pyrogram / cbgram v2)</b>\n\n"
                f"Send your Telegram Premium User Account <code>SESSION_STRING</code> now.\n"
                f"<i>Your message will be automatically deleted right after saving for security.</i>\n"
                f"<i>Timeout: {_INPUT_TIMEOUT}s</i>",
                reply_markup=InlineKeyboardMarkup([[btn("✖️ Cancel", callback_data="panel:session", style="danger")]]),
            )
            await cb.answer()

        elif action == "test_session":
            has_ch, _, _ = await _has_log_or_dump_channel()
            if not has_ch:
                await cb.answer("❌ Configure a Log Channel or Dump Channel first!", show_alert=True)
                return
            saved = await db.get_session_string()
            if not saved:
                await cb.answer("No session string saved yet!", show_alert=True)
            else:
                await cb.answer("🧪 Testing & connecting User Session...")
                try:
                    info = await start_user_session(saved)
                    await cb.message.reply_text(
                        f"<b>✅ User Session Connected!</b>\n"
                        f"<b>• Account:</b> {html.escape(str(info.get('name')))} (@{info.get('username') or 'none'})\n"
                        f"<b>• Premium:</b> <code>{'⭐ YES (4GB)' if info.get('is_premium') else 'No (2GB)'}</code>"
                    )
                except Exception as se:
                    await cb.message.reply_text(f"<b>❌ Session Connection Failed:</b> <code>{html.escape(str(se))}</code>")
                text, buttons = await _render_session_panel()
                await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "clear_session":
            await db.set_session_string(None)
            await stop_user_session()
            await cb.answer("🗑 User Session cleared!", show_alert=True)
            text, buttons = await _render_session_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "gdrive":
            text, buttons = await _render_gdrive_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)
            await cb.answer()

        elif action == "set_gdrive":
            if cb.from_user.id not in owner:
                await cb.answer("🔒 Only Bot Owner can upload token.pickle!", show_alert=True)
                return
            if cb.message.chat.type != enums.ChatType.PRIVATE:
                await cb.answer("🔒 For security, upload token.pickle in Private DM with the bot!", show_alert=True)
                return
            _panel_input_state[cid_key] = {
                "action": "set_gdrive",
                "expires": time.time() + _INPUT_TIMEOUT,
                "panel_msg": cb.message,
            }
            await cb.message.edit_text(
                f"╭── {bsc('📤 UPLOAD GOOGLE DRIVE TOKEN.PICKLE')}\n"
                f"│ {sc('Send your')} <code>token.pickle</code> {sc('file as a document now.')}\n"
                f"│ <i>{sc('Your uploaded file message will be deleted immediately after saving for security.')}</i>\n"
                f"│ <i>{sc('Timeout')}: {_INPUT_TIMEOUT}s</i>\n"
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
                reply_markup=InlineKeyboardMarkup([[btn("✖️ Cancel", callback_data="panel:gdrive", style="danger")]]),
            )
            await cb.answer()

        elif action == "test_gdrive":
            if not has_token_pickle():
                await cb.answer("No token.pickle uploaded yet!", show_alert=True)
                return
            await cb.answer("🧪 Testing Google Drive authentication...")
            try:
                def _test_drive():
                    api = DriveAPI()
                    about = api.service.about().get(fields="user(displayName,emailAddress)").execute()
                    return about.get("user", {})
                uinfo = await asyncio.to_thread(_test_drive)
                d_name = html.escape(str(uinfo.get("displayName") or "Google Drive User"))
                await cb.message.reply_text(
                    f"<b>✅ Google Drive Authenticated!</b>\n"
                    f"<b>• Account:</b> <code>{d_name}</code>\n"
                    f"<b>• Status:</b> <code>Ready for files &amp; folders (/ddl, /batch, /merge)</code>"
                )
            except Exception as de:
                await cb.message.reply_text(f"<b>❌ Drive Auth Failed:</b> <code>{html.escape(str(de)[:300])}</code>")
            text, buttons = await _render_gdrive_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "del_gdrive":
            if cb.from_user.id not in owner:
                await cb.answer("🔒 Only Bot Owner can delete token.pickle!", show_alert=True)
                return
            if os.path.isfile(TOKEN_PICKLE_PATH):
                try:
                    os.remove(TOKEN_PICKLE_PATH)
                except OSError:
                    pass
                await cb.answer("🗑 token.pickle deleted!", show_alert=True)
            else:
                await cb.answer("No token.pickle found.", show_alert=True)
            text, buttons = await _render_gdrive_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "toggle_fwd":
            page = int(parts[2]) if len(parts) > 2 else 0
            cur = await db.get_auto_forward()
            await db.set_auto_forward(not cur)
            await cb.answer(f"Auto-Post {'Enabled' if not cur else 'Disabled'}!")
            text, buttons = await _render_channels_panel(page)
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "clr_log":
            await db.set_log_channel(None)
            await cb.answer("🗑 Log channel cleared (optional)!", show_alert=True)
            text, buttons = await _render_channels_panel(0)
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "del_ch":
            target_ch = int(parts[2])
            page = int(parts[3]) if len(parts) > 3 else 0
            removed = await db.remove_channel(target_ch)
            await cb.answer("🗑 Channel removed!" if removed else "Already removed.")
            text, buttons = await _render_channels_panel(page)
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "del_sudo":
            target_uid = parts[2]
            page = int(parts[3]) if len(parts) > 3 else 0
            if int(target_uid) in owner:
                await cb.answer("👑 Owners cannot be removed!", show_alert=True)
                return
            lst = [x for x in _parse_id_list(await db.get_sudo()) if x != target_uid]
            await db.set_sudo(" ".join(lst))
            await cb.answer(f"🗑 Removed Admin {target_uid}!")
            text, buttons = await _render_admins_panel(page)
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "clear_all_sudo":
            await db.set_sudo("")
            await cb.answer("🔥 Cleared all DB Admins! (Owners remain active)", show_alert=True)
            text, buttons = await _render_admins_panel(0)
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "del_auth":
            target_cid = parts[2]
            page = int(parts[3]) if len(parts) > 3 else 0
            lst = [x for x in _parse_id_list(await db.get_chat()) if x != target_cid]
            await db.set_chat(" ".join(lst))
            await cb.answer(f"🗑 Removed Auth Chat {target_cid}!")
            text, buttons = await _render_auths_panel(page)
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "clear_all_auth":
            await db.set_chat("")
            await cb.answer("🔥 Cleared all DB Auth Chats!", show_alert=True)
            text, buttons = await _render_auths_panel(0)
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "auth_this_chat":
            this_cid = str(cb.message.chat.id)
            lst = _parse_id_list(await db.get_chat())
            if this_cid not in lst:
                lst.append(this_cid)
                await db.set_chat(" ".join(lst))
                await cb.answer(f"✅ Authorized this chat ({this_cid})!", show_alert=True)
            else:
                await cb.answer("ℹ️ This chat is already authorized.")
            text, buttons = await _render_auths_panel(0)
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "toggle_public":
            cur = await db.get_public_mode()
            await db.set_public_mode(not cur)
            await cb.answer(f"Public Mode {'Enabled' if not cur else 'Disabled'}!")
            text, buttons = await _render_main_panel()
            await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "toggle_public_auth":
            page = int(parts[2]) if len(parts) > 2 else 0
            cur = await db.get_public_mode()
            await db.set_public_mode(not cur)
            await cb.answer(f"Public Mode {'Enabled' if not cur else 'Disabled'}!")
            text, buttons = await _render_auths_panel(page)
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
                from .. import memory_file
                from ..utils.log_sanitizer import sanitize_log_text
                await cb.answer("📜 Sending sanitized log file to your DM...")
                with open(log_path, "r", encoding="utf-8", errors="replace") as lf:
                    safe_logs = sanitize_log_text(lf.read())
                doc = memory_file(name="ALONEKINGSTAR_logs.txt", contents=safe_logs, bytes=True)
                await client.send_document(
                    chat_id=cb.from_user.id,
                    document=doc,
                    caption=f"<b>📜 {BOT_NAME} — Bot Logs (🔒 Sanitized)</b>",
                )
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
            "broadcast",
        ):
            prompts = {
                "add_ch": (
                    "<b>➕ Add Dump Channel(s)</b>\n\n"
                    "Send one or more Channel IDs (e.g. <code>-1001234567890</code>), <code>@username</code>, "
                    "or <b>forward a message</b> from the channel."
                ),
                "rm_ch": "<b>➖ Remove Dump Channel(s)</b>\n\nSend one or more Channel IDs (e.g. <code>-1001234567890</code>) to remove.",
                "set_log": (
                    "<b>📝 Set Log Channel</b>\n\n"
                    "Send the Channel ID (e.g. <code>-1001234567890</code>), <code>@username</code>, "
                    "or <b>forward a message</b> from the channel."
                ),
                "add_auth": (
                    "<b>➕ Add Authorized Chat(s) / User(s)</b>\n\n"
                    "Send one or multiple User/Group IDs separated by spaces or new lines, "
                    "a <code>@username</code>, or <b>forward a message</b> from the user/chat."
                ),
                "rm_auth": (
                    "<b>➖ Remove Authorized Chat(s) / User(s)</b>\n\n"
                    "Send one or multiple IDs separated by spaces or new lines to remove."
                ),
                "add_sudo": (
                    "<b>🛡 Add Admin(s)</b>\n\n"
                    "Send one or multiple Telegram User IDs separated by spaces or new lines, "
                    "a <code>@username</code>, or <b>forward a message</b> from the user."
                ),
                "rm_sudo": (
                    "<b>🗑 Remove Admin(s)</b>\n\n"
                    "Send one or multiple Telegram User IDs separated by spaces or new lines to revoke Admin access."
                ),
                "edit_meta": (
                    "<b>✏️ Edit Metadata Title</b>\n\n"
                    "Send the new metadata title text (e.g. <code>ALONEKINGSTAR (@ALONEKINGSTARBACKAGAIN)</code>)."
                ),
                "edit_wm": (
                    "<b>💧 Edit Watermark Text</b>\n\n"
                    "Send the new watermark text (e.g. <code>Encoded By @ALONEKINGSTARBACKAGAIN</code>)."
                ),
                "broadcast": (
                    "<b>📣 Broadcast Message</b>\n\n"
                    "Send the message (text or media) you want to broadcast to all registered bot users."
                ),
            }
            _panel_input_state[cid_key] = {
                "action": action,
                "expires": time.time() + _INPUT_TIMEOUT,
                "panel_msg": cb.message,
            }
            await cb.message.edit_text(
                prompts[action] + f"\n\n<i>Send your reply within {_INPUT_TIMEOUT} seconds, or click Cancel below.</i>",
                reply_markup=InlineKeyboardMarkup(
                    [[btn("❌ Cancel", callback_data="panel:cancel_input")]]
                ),
            )
            await cb.answer()

        elif action == "cancel_input":
            _panel_input_state.pop(cid_key, None)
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


async def _resolve_targets(client: Client, message: Message) -> list:
    """Resolve one or multiple (id, title) targets from forwarded message, @usernames, or IDs."""
    results = []
    if getattr(message, "forward_from_chat", None):
        chat = message.forward_from_chat
        return [(int(chat.id), chat.title or str(chat.id))]
    if getattr(message, "forward_from", None):
        user = message.forward_from
        name = " ".join(filter(None, [user.first_name, user.last_name])) or str(user.id)
        return [(int(user.id), name)]

    raw = (message.text or "").strip()
    if not raw:
        return []

    tokens = [t.strip() for t in re.split(r"[\s,]+", raw) if t.strip()]
    for tok in tokens:
        if tok.startswith("@") or "t.me/" in tok:
            handle = tok.split("t.me/")[-1].strip("/")
            if not handle.startswith("@"):
                handle = "@" + handle
            try:
                chat = await client.get_chat(handle)
                title = chat.title or getattr(chat, "first_name", None) or handle
                results.append((int(chat.id), title))
            except Exception:
                continue
        else:
            try:
                cid = int(tok)
            except ValueError:
                continue
            try:
                chat = await client.get_chat(cid)
                title = chat.title or getattr(chat, "first_name", None) or str(cid)
                results.append((int(chat.id), title))
            except Exception:
                results.append((cid, str(cid)))
    return results


@app.on_message(filters.incoming, group=2)
async def panel_input_listener(client: Client, message: Message):
    if not message.from_user or not message.chat:
        return
    key = (message.chat.id, message.from_user.id)
    state = _panel_input_state.get(key)
    if not state:
        return

    if time.time() > state["expires"]:
        _panel_input_state.pop(key, None)
        return

    # Ignore if user runs another slash command (except during broadcast where text may start with anything)
    action = state["action"]
    if action != "broadcast" and message.text and message.text.startswith("/"):
        return

    panel_msg = state.get("panel_msg") or state.get("msg")
    _panel_input_state.pop(key, None)

    try:
        if action == "set_gdrive":
            if message.from_user.id not in owner or message.chat.type != enums.ChatType.PRIVATE:
                await message.reply_text("<b>🔒 Owner Private DM only.</b>")
                return
            if not message.document:
                await message.reply_text("<b>❌ Please upload <code>token.pickle</code> as a file/document.</b>")
                return
            tmp_tok = os.path.join(download_dir, f"tmp_tok_{int(time.time())}.pickle")
            os.makedirs(download_dir, exist_ok=True)
            try:
                dl_p = await message.download(file_name=tmp_tok)
                if not dl_p or not os.path.isfile(dl_p):
                    raise RuntimeError("Failed to download uploaded file.")
                with open(dl_p, "rb") as tf:
                    creds = pickle.load(tf)
                if not (hasattr(creds, "token") or hasattr(creds, "refresh_token")):
                    raise ValueError("File is not a valid Google OAuth token.pickle.")
                shutil.move(dl_p, TOKEN_PICKLE_PATH)
                try:
                    os.chmod(TOKEN_PICKLE_PATH, 0o600)
                except OSError:
                    pass
                try:
                    await message.delete()
                except Exception:
                    pass
                await message.reply_text(
                    f"<b>✅ Google Drive <code>token.pickle</code> Saved Securely!</b>\n"
                    f"<i>You can now download Google Drive files &amp; folders in /ddl, /batch, and /merge.</i>"
                )
            except Exception as te:
                if os.path.isfile(tmp_tok):
                    try:
                        os.remove(tmp_tok)
                    except OSError:
                        pass
                await message.reply_text(f"<b>❌ Invalid token.pickle:</b> <code>{html.escape(str(te)[:300])}</code>")
            text, buttons = await _render_gdrive_panel()
            try:
                await panel_msg.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)
            except Exception:
                pass

        elif action == "add_ch":
            targets = await _resolve_targets(client, message)
            if not targets:
                await message.reply_text("<b>❌ Could not parse any channel ID or username.</b>")
                return
            added_lines = []
            for cid, title in targets:
                added = await db.add_channel(cid, title)
                status = "✅ Added" if added else "ℹ️ Exists"
                added_lines.append(f"• {status}: <b>{html.escape(str(title))}</b> (<code>{cid}</code>)")
            await message.reply_text("<b>📢 Dump Channels Updated</b>\n\n" + "\n".join(added_lines))
            text, buttons = await _render_channels_panel(0)
            await panel_msg.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "rm_ch":
            targets = await _resolve_targets(client, message)
            if not targets:
                await message.reply_text("<b>❌ Invalid Channel ID(s).</b>")
                return
            removed_lines = []
            for cid, _ in targets:
                removed = await db.remove_channel(cid)
                removed_lines.append(f"• {'🗑 Removed' if removed else 'ℹ️ Not found'}: <code>{cid}</code>")
            await message.reply_text("<b>📢 Dump Channels Updated</b>\n\n" + "\n".join(removed_lines))
            text, buttons = await _render_channels_panel(0)
            await panel_msg.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "set_log":
            targets = await _resolve_targets(client, message)
            if not targets:
                await message.reply_text("<b>❌ Invalid Channel ID or username.</b>")
                return
            cid, title = targets[0]
            await db.set_log_channel(cid)
            await message.reply_text(
                f"<b>✅ Log Channel Updated!</b>\n<b>• Name:</b> {html.escape(str(title))}\n<b>• ID:</b> <code>{cid}</code>"
            )
            text, buttons = await _render_channels_panel(0)
            await panel_msg.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "add_auth":
            targets = await _resolve_targets(client, message)
            if not targets:
                await message.reply_text("<b>❌ Could not parse any Chat/User ID.</b>")
                return
            lst = _parse_id_list(await db.get_chat())
            added = []
            for tid, _ in targets:
                if str(tid) not in lst:
                    lst.append(str(tid))
                    added.append(str(tid))
            await db.set_chat(" ".join(lst))
            await message.reply_text(
                f"<b>✅ Authorized Chats Updated!</b>\n"
                f"<b>• Added ({len(added)}):</b> <code>{', '.join(added) or 'None (already exists)'}</code>\n"
                f"<b>• Total DB Auth Chats:</b> <code>{len(lst)}</code>"
            )
            text, buttons = await _render_auths_panel(0)
            await panel_msg.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "rm_auth":
            targets = await _resolve_targets(client, message)
            if not targets:
                await message.reply_text("<b>❌ Could not parse any Chat/User ID.</b>")
                return
            rm_set = {str(tid) for tid, _ in targets}
            lst = _parse_id_list(await db.get_chat())
            new_lst = [x for x in lst if x not in rm_set]
            removed = [x for x in lst if x in rm_set]
            await db.set_chat(" ".join(new_lst))
            await message.reply_text(
                f"<b>🗑 Authorized Chats Updated!</b>\n"
                f"<b>• Removed ({len(removed)}):</b> <code>{', '.join(removed) or 'None found'}</code>\n"
                f"<b>• Remaining DB Auth Chats:</b> <code>{len(new_lst)}</code>"
            )
            text, buttons = await _render_auths_panel(0)
            await panel_msg.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "add_sudo":
            targets = await _resolve_targets(client, message)
            if not targets:
                await message.reply_text("<b>❌ Could not parse any User ID.</b>")
                return
            lst = _parse_id_list(await db.get_sudo())
            added = []
            for tid, _ in targets:
                if str(tid) not in lst and tid not in owner:
                    lst.append(str(tid))
                    added.append(str(tid))
            await db.set_sudo(" ".join(lst))
            await message.reply_text(
                f"<b>🛡 Admins Updated!</b>\n"
                f"<b>• Added ({len(added)}):</b> <code>{', '.join(added) or 'None (already Admin/Owner)'}</code>\n"
                f"<b>• Total DB Admins:</b> <code>{len(lst)}</code>"
            )
            text, buttons = await _render_admins_panel(0)
            await panel_msg.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

        elif action == "rm_sudo":
            targets = await _resolve_targets(client, message)
            if not targets:
                await message.reply_text("<b>❌ Could not parse any User ID.</b>")
                return
            rm_set = {str(tid) for tid, _ in targets if tid not in owner}
            lst = _parse_id_list(await db.get_sudo())
            new_lst = [x for x in lst if x not in rm_set]
            removed = [x for x in lst if x in rm_set]
            await db.set_sudo(" ".join(new_lst))
            await message.reply_text(
                f"<b>🗑 Admins Updated!</b>\n"
                f"<b>• Removed ({len(removed)}):</b> <code>{', '.join(removed) or 'None found (Owners are protected)'}</code>\n"
                f"<b>• Remaining DB Admins:</b> <code>{len(new_lst)}</code>"
            )
            text, buttons = await _render_admins_panel(0)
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

        elif action == "set_session":
            chat_id = message.chat.id
            has_ch, _, _ = await _has_log_or_dump_channel()
            if not has_ch:
                try:
                    await message.delete()
                except Exception:
                    pass
                await client.send_message(
                    chat_id,
                    f"╭── {bsc('❌ LOG / DUMP CHANNEL NOT CONFIGURED')}\n"
                    f"│ {sc('Cannot save or use User Session until a Log Channel or Dump Channel is configured in')} <code>/panel</code> → <b>{sc('Channels & Log')}</b>.\n"
                    f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
                )
                return
            raw_text = message.text or message.caption or ""
            if not raw_text.strip() and message.document and (message.document.file_size or 0) <= 65536:
                try:
                    tmp_doc = await message.download(in_memory=True)
                    raw_text = tmp_doc.getvalue().decode("utf-8", errors="ignore")
                except Exception:
                    raw_text = ""
            raw_sess = re.sub(r"[\s`\"']+", "", raw_text)
            try:
                await message.delete()
            except Exception:
                pass
            if not raw_sess or len(raw_sess) < 50:
                await client.send_message(
                    chat_id,
                    f"╭── {bsc('❌ INVALID SESSION STRING')}\n"
                    f"│ {sc('Please send a valid Pyrogram / cbgram v2 user session string (text or .txt file).')}\n"
                    f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
                )
                return
            status_m = await client.send_message(chat_id, f"🔑 {bsc('VALIDATING & STARTING CBGRAM USER SESSION...')}")
            try:
                info = await start_user_session(raw_sess)
                await db.set_session_string(raw_sess)
                await status_m.edit_text(
                    f"╭── {bsc('✅ USER SESSION SAVED & ACTIVE!')}\n"
                    f"│ ▸ {sc('Account')}: <b>{html.escape(str(info.get('name')))}</b> (@{info.get('username') or 'none'})\n"
                    f"│ ▸ {sc('Max Upload')}: <code>{info.get('max_gb', 2)}GB</code> ({'⭐ Premium' if info.get('is_premium') else 'Standard'})\n"
                    f"│ <i>{sc('Files >2GB will upload via this session to Log/Dump Channel and copy to User DM.')}</i>\n"
                    f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
                )
            except Exception as se:
                await status_m.edit_text(
                    f"╭── {bsc('❌ SESSION STRING FAILED')}\n"
                    f"│ ▸ {sc('Reason')}: <code>{html.escape(str(se)[:300])}</code>\n"
                    f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
                )
            if panel_msg:
                try:
                    text, buttons = await _render_session_panel()
                    await panel_msg.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)
                except Exception:
                    pass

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

        elif action == "broadcast":
            status_msg = await message.reply_text("<b>📣 Broadcasting message to all users...</b>")
            sent = 0
            failed = 0
            cursor = await db.get_all_users()
            async for user_doc in cursor:
                target_id = user_doc.get("id")
                if not target_id:
                    continue
                try:
                    await message.copy(chat_id=int(target_id))
                    sent += 1
                    await asyncio.sleep(0.05)
                except FloodWait as fw:
                    await asyncio.sleep(fw.value + 1)
                    try:
                        await message.copy(chat_id=int(target_id))
                        sent += 1
                    except Exception:
                        failed += 1
                except Exception:
                    failed += 1
            await status_msg.edit_text(
                f"<b>📣 Broadcast Complete!</b>\n\n"
                f"<b>• Delivered:</b> <code>{sent}</code>\n"
                f"<b>• Failed / Blocked:</b> <code>{failed}</code>"
            )
            text, buttons = await _render_ops_panel()
            await panel_msg.edit_text(text, disable_web_page_preview=True, reply_markup=buttons)

    except Exception as e:
        LOGGER.error(f"Panel input listener error ({action}): {e}")
        try:
            await client.send_message(message.chat.id, f"<b>❌ Panel action failed:</b> <code>{html.escape(str(e))}</code>")
        except Exception:
            pass


@app.on_message(filters.command("setsession"))
async def setsession_command(client: Client, message: Message):
    if not await _is_admin(message):
        await message.reply_text(f"🔒 {bsc('ADMIN ONLY COMMAND.')}")
        return
    chat_id = message.chat.id
    parts = (message.text or "").split(None, 1)
    raw_sess = re.sub(r"[\s`\"']+", "", parts[1]) if len(parts) > 1 else ""
    try:
        await message.delete()
    except Exception:
        pass
    has_ch, _, _ = await _has_log_or_dump_channel()
    if not has_ch:
        await client.send_message(
            chat_id,
            f"╭── {bsc('❌ LOG / DUMP CHANNEL NOT CONFIGURED')}\n"
            f"│ {sc('Configure a Log Channel or Dump Channel in')} <code>/panel</code> → <b>{sc('Channels & Log')}</b> {sc('first.')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
        )
        return
    if not raw_sess or len(raw_sess) < 50:
        await client.send_message(
            chat_id,
            f"⚠️ {bsc('USAGE')}: <code>/setsession YOUR_PYROGRAM_V2_SESSION_STRING</code>",
        )
        return
    status_m = await client.send_message(chat_id, f"🔑 {bsc('VALIDATING & STARTING CBGRAM USER SESSION...')}")
    try:
        info = await start_user_session(raw_sess)
        await db.set_session_string(raw_sess)
        await status_m.edit_text(
            f"╭── {bsc('✅ USER SESSION SAVED & ACTIVE!')}\n"
            f"│ ▸ {sc('Account')}: <b>{html.escape(str(info.get('name')))}</b> (@{info.get('username') or 'none'})\n"
            f"│ ▸ {sc('Max Upload')}: <code>{info.get('max_gb', 2)}GB</code> ({'⭐ Premium' if info.get('is_premium') else 'Standard'})\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
    except Exception as se:
        await status_m.edit_text(
            f"╭── {bsc('❌ SESSION STRING FAILED')}\n"
            f"│ ▸ {sc('Reason')}: <code>{html.escape(str(se)[:300])}</code>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
