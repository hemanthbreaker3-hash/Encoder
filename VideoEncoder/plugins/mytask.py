import html
import math
import os
import time
from urllib.parse import unquote_plus

from pyrogram import filters
from pyrogram.errors import MessageNotModified
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup

from .. import BOT_HANDLE, BOT_NAME, app, data
from ..utils.cmd_parser import parse_command_flags
from ..utils.database.add_user import AddUserToDatabase
from ..utils.display_progress import TimeFormatter
from ..utils.helper import check_chat
from ..utils.task_tracker import get_active_task
from ..utils.ui_style import bsc, btn, sc


def _progress_bar(percent: float, length: int = 10) -> str:
    pct = max(0.0, min(100.0, float(percent or 0.0)))
    filled = max(0, min(length, math.floor(pct / (100.0 / length))))
    return "█" * filled + "░" * (length - filled)


def _describe_queued_msg(msg) -> tuple:
    """Return (display_name, mode_tag, qualities_str) for a queued Message object."""
    parsed = parse_command_flags(msg.text or msg.caption)
    name = parsed.get("custom_name")
    if not name:
        if msg.video and msg.video.file_name:
            name = msg.video.file_name
        elif msg.document and msg.document.file_name:
            name = msg.document.file_name
        elif msg.reply_to_message:
            if msg.reply_to_message.video and msg.reply_to_message.video.file_name:
                name = msg.reply_to_message.video.file_name
            elif msg.reply_to_message.document and msg.reply_to_message.document.file_name:
                name = msg.reply_to_message.document.file_name
        elif parsed.get("url"):
            name = unquote_plus(os.path.basename(parsed["url"].split("?")[0])) or parsed["url"]
    name = (name or "Media Task")[:48]
    mode_tag = "Compress" if parsed["mode"] == "compress" else "Encode"
    q_list = parsed.get("qualities") or [None]
    q_str = ",".join("Source" if (not q or q == "OG") else f"{q}p" for q in q_list)
    return name, mode_tag, q_str


def _render_mytask(user_id: int, user_mention: str, page: int = 0):
    active = get_active_task()
    total_global = len(data)

    # Identify user's active & queued tasks
    user_has_active = bool(active and active.get("user_id") == user_id)
    if not user_has_active and data:
        first_uid = data[0].from_user.id if data[0].from_user else None
        if first_uid == user_id:
            user_has_active = True

    user_queued = []
    for idx, m in enumerate(data):
        m_uid = m.from_user.id if m.from_user else None
        if m_uid == user_id and idx > 0:
            user_queued.append((idx + 1, m))

    active_count = 1 if user_has_active else 0
    queued_count = len(user_queued)
    user_total = active_count + queued_count

    lines = [
        f"╭── {bsc(f'✦ {BOT_NAME} • MY TASKS ✦')}",
        f"│ 👤 {sc('User')}: {user_mention}",
        "│",
    ]

    if user_has_active and active and active.get("user_id") == user_id:
        pct = float(active.get("percent") or 0.0)
        bar = _progress_bar(pct)
        stage = active.get("stage") or "Processing"
        fname = html.escape(str(active.get("filename") or "Media Task")[:52])
        mode_lbl = "Compress" if active.get("mode") == "compress" else "Encode"
        qual = html.escape(str(active.get("quality") or "Source"))
        pass_info = f" ({active['pass_info']})" if active.get("pass_info") else ""
        speed = html.escape(str(active.get("speed") or "—"))
        processed = html.escape(str(active.get("processed") or "—"))
        total = html.escape(str(active.get("total") or "—"))
        eta = html.escape(str(active.get("eta") or "Calculating..."))
        started_at = active.get("started_at")
        elapsed = TimeFormatter(time.time() - started_at) if started_at else str(active.get("elapsed") or "0s")

        lines.extend([
            f"│ {bsc(f'🟢 ACTIVE TASK • {stage.upper()}{pass_info}')}",
            f"│ [{bar}] <code>{pct:.1f}%</code>",
            f"│ ▸ {sc('File')}: <code>{fname}</code>",
            f"│ ▸ {sc('Mode')}: <code>{mode_lbl}</code>  •  {sc('Quality')}: <code>{qual}</code>",
            f"│ ▸ {sc('Progress')}: <code>{processed}</code> / <code>{total}</code>",
            f"│ ▸ {sc('Speed')}: <code>{speed}</code>",
            f"│ ▸ {sc('Elapsed')}: <code>{elapsed}</code>  •  {sc('ETA')}: <code>{eta}</code>",
            "│",
        ])
    elif user_has_active:
        name, mode_tag, q_str = _describe_queued_msg(data[0])
        lines.extend([
            f"│ {bsc('🟢 ACTIVE TASK • STARTING...')}",
            f"│ [{_progress_bar(0)}] <code>0.0%</code>",
            f"│ ▸ {sc('File')}: <code>{html.escape(name)}</code>",
            f"│ ▸ {sc('Mode')}: <code>{mode_tag}</code>  •  {sc('Quality')}: <code>{html.escape(q_str)}</code>",
            f"│ ▸ {sc('ETA')}: <code>Calculating...</code>",
            "│",
        ])
    else:
        lines.extend([
            f"│ 🥱 {bsc('NO ACTIVE TASK RUNNING FOR YOU.')}",
            "│",
        ])

    per_page = 5
    total_pages = max(1, (queued_count + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))

    if user_queued:
        start_i = page * per_page
        page_lbl = f" • {sc('Page')} {page + 1}/{total_pages}" if total_pages > 1 else ""
        lines.append(f"│ {bsc(f'⏳ YOUR QUEUED TASKS ({queued_count})')}{page_lbl}")
        for pos, qm in user_queued[start_i : start_i + per_page]:
            qname, qmode, qres = _describe_queued_msg(qm)
            lines.append(
                f"│ ▸ <code>#{pos}</code> <code>{html.escape(qname)}</code> ({qmode} • {html.escape(qres)})"
            )
        lines.append("│")

    lines.extend([
        f"│ {bsc('📊 TASK TOTALS')}",
        f"│ ▸ {sc('Your Tasks')}: <code>{active_count}</code> {sc('Active')} • <code>{queued_count}</code> {sc('Queued')} • <code>{user_total}</code> {sc('Total')}",
        f"│ ▸ {sc('Global Queue')}: <code>{total_global}</code> {sc('Total')}",
        "│",
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
    ])

    rows = []
    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(btn("⬅️ Prev", callback_data=f"mytask:page:{user_id}:{page - 1}", style="primary"))
        nav.append(btn(f"📄 {page + 1}/{total_pages}", callback_data=f"mytask:noop:{user_id}"))
        if page + 1 < total_pages:
            nav.append(btn("Next ➡️", callback_data=f"mytask:page:{user_id}:{page + 1}", style="primary"))
        rows.append(nav)

    row1 = [btn("🔄 Refresh", callback_data=f"mytask:refresh:{user_id}:{page}")]
    if user_has_active:
        row1.append(btn("🛑 Cancel Task", callback_data="cancel"))
    rows.append(row1)
    rows.append([btn("❌ Close", callback_data="closeMeh")])
    markup = InlineKeyboardMarkup(rows)
    return "\n".join(lines), markup


@app.on_message(filters.command(["mytask", "mytasks"]))
async def mytask_command(client, message):
    c = await check_chat(message, chat="Both")
    if not c:
        return
    await AddUserToDatabase(client, message)
    uid = message.from_user.id if message.from_user else 0
    mention = message.from_user.mention if message.from_user else "User"
    text, markup = _render_mytask(uid, mention)
    await message.reply_text(text, disable_web_page_preview=True, reply_markup=markup)


@app.on_callback_query(filters.regex("^mytask:"), group=1)
async def mytask_callbacks(client, cb: CallbackQuery):
    parts = cb.data.split(":")
    sub_act = parts[1] if len(parts) > 1 else "refresh"
    if sub_act == "noop":
        await cb.answer()
        return
    target_uid = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else cb.from_user.id
    page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
    if cb.from_user.id != target_uid:
        await cb.answer("Use /mytask to view your own tasks!", show_alert=True)
        return
    text, markup = _render_mytask(cb.from_user.id, cb.from_user.mention, page=page)
    try:
        await cb.message.edit_text(text, disable_web_page_preview=True, reply_markup=markup)
        await cb.answer("🔄 Refreshed!")
    except MessageNotModified:
        await cb.answer("Already up to date!")
    except Exception:
        await cb.answer()
