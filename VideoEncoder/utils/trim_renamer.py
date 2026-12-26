import asyncio
import html
import os
import re
import secrets
import time
from typing import Dict, List, Optional, Tuple

from pyrogram.errors import FloodWait, MessageNotModified
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from .. import BOT_HANDLE, BOT_NAME, LOGGER, bot_token
from .cmd_parser import _fmt_trim_ts, parse_trim_ranges_from_str
from .ui_style import (
    bot_api_answer_callback_query,
    bot_api_delete_message,
    bot_api_edit_message_text,
    bot_api_send_message,
    bsc,
    btn,
    sc,
)

# Active pre-upload trim rename & selector sessions keyed by (chat_id, user_id)
_TRIM_RENAME_SESSIONS: Dict[Tuple[int, int], dict] = {}
_TRIM_RENAME_BY_TOKEN: Dict[str, Tuple[int, int]] = {}

# Active interactive trim-range input sessions (for /trim or /dl -trim without timestamps)
_TRIM_RANGE_SESSIONS: Dict[Tuple[int, int], dict] = {}
_TRIM_RANGE_BY_TOKEN: Dict[str, Tuple[int, int]] = {}

# Matches: "1. Name", "1) Name", "1 - Name", "1: Name", "1 Name", "#1 Name", "#1. Name"
_SERIAL_LINE_RE = re.compile(r"^\s*#?(\d+)\s*(?:[.)\-:]|\s+-\s+|\s+)\s*(.+?)\s*$")
_VALID_EXT_RE = re.compile(r"^\.[a-zA-Z0-9]{2,5}$")
_VIDEO_REMUX_EXTS = {".mkv", ".mp4", ".mov", ".m4v", ".ts", ".webm"}


def _humanbytes(size: int) -> str:
    if not size:
        return "0 B"
    power = 1024
    n = 0
    units = ["B", "KB", "MB", "GB", "TB"]
    val = float(size)
    while val >= power and n < len(units) - 1:
        val /= power
        n += 1
    return f"{val:.2f} {units[n]}"


def _sanitize_trim_name(raw: str, orig_ext: str) -> str:
    """Keep user's exact custom name verbatim (with optional extension); sanitize only illegal path chars."""
    clean = re.sub(r'[\\/:*?"<>|\r\n]+', "", (raw or "").strip()).strip(". ")
    if not clean:
        return ""
    stem, ext = os.path.splitext(clean)
    if ext and _VALID_EXT_RE.match(ext):
        return f"{stem.strip()}{ext}"
    return f"{clean}{orig_ext}"


async def _safe_answer_cb(cb: CallbackQuery, text: str = "", show_alert: bool = False) -> None:
    """Answer callback safely using cbgram with Official Telegram Bot API fallback; never aborts callback logic."""
    try:
        await cb.answer(text or None, show_alert=show_alert)
        return
    except Exception:
        pass
    try:
        cb_id = getattr(cb, "id", None)
        if cb_id and bot_token:
            await bot_api_answer_callback_query(bot_token, str(cb_id), text=text or None, show_alert=show_alert)
    except Exception:
        pass


async def _safe_delete_msg(msg: Optional[Message]) -> None:
    if msg is None:
        return
    try:
        await msg.delete()
        return
    except Exception:
        pass
    try:
        cid = msg.chat.id if getattr(msg, "chat", None) else None
        mid = getattr(msg, "id", None)
        if cid and mid and bot_token:
            await bot_api_delete_message(bot_token, cid, int(mid))
    except Exception:
        pass


async def _safe_edit_or_send(
    sess: dict,
    text: str,
    kb: Optional[InlineKeyboardMarkup] = None,
    fallback_msg: Optional[Message] = None,
) -> bool:
    """
    Edit the active trim menu message cleanly using Official Telegram Bot API + cbgram.
    Handles FloodWait by sleeping & retrying, ignores MessageNotModified, and falls back
    to sending a fresh menu only if the original message is gone.
    """
    panel = sess.get("panel_msg")
    client = getattr(panel, "_client", None) or getattr(sess.get("origin_msg"), "_client", None)
    chat_id = sess.get("chat_id") or (panel.chat.id if panel and getattr(panel, "chat", None) else None)
    thread_id = sess.get("thread_id")

    if panel is not None:
        for attempt in range(2):
            try:
                edited = await panel.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
                if edited is not None:
                    sess["panel_msg"] = edited
                return True
            except MessageNotModified:
                return True
            except FloodWait as fw:
                wait_s = min(float(getattr(fw, "value", 3) or 3), 10.0)
                await asyncio.sleep(wait_s)
                if attempt == 0:
                    continue
            except Exception as e:
                # Direct Official Telegram Bot API retry before giving up on editing
                if chat_id and getattr(panel, "id", None) and bot_token:
                    try:
                        api_msg = await bot_api_edit_message_text(
                            client,
                            bot_token,
                            chat_id,
                            int(panel.id),
                            text,
                            reply_markup=kb,
                            parse_mode="HTML",
                            disable_web_page_preview=True,
                        )
                        if api_msg is not None:
                            sess["panel_msg"] = api_msg
                            return True
                    except MessageNotModified:
                        return True
                    except FloodWait as fw2:
                        await asyncio.sleep(min(float(getattr(fw2, "value", 3) or 3), 10.0))
                        if attempt == 0:
                            continue
                    except Exception:
                        pass
                LOGGER.warning(f"Trim panel edit_text failed, sending fresh menu: {e}")
                break

    old_panel = sess.get("panel_msg")
    target = fallback_msg or sess.get("origin_msg")
    if target is not None:
        try:
            sess["panel_msg"] = await target.reply_text(text, reply_markup=kb, disable_web_page_preview=True)
            if old_panel is not None and old_panel is not sess["panel_msg"]:
                await _safe_delete_msg(old_panel)
            return True
        except Exception as e2:
            if chat_id and bot_token:
                try:
                    api_sent = await bot_api_send_message(
                        client,
                        bot_token,
                        chat_id,
                        text,
                        reply_markup=kb,
                        parse_mode="HTML",
                        disable_web_page_preview=True,
                        reply_to_message_id=getattr(target, "id", None),
                        message_thread_id=thread_id,
                    )
                    if api_sent is not None:
                        sess["panel_msg"] = api_sent
                        if old_panel is not None:
                            await _safe_delete_msg(old_panel)
                        return True
                except Exception:
                    pass
            LOGGER.warning(f"Trim panel reply_text failed: {e2}")
    return False


# =====================================================================
# 1. Interactive Trim Range Input Menu (when /trim or /dl -trim has no timestamps)
# =====================================================================

def _render_trim_range_panel(sess: dict) -> Tuple[str, InlineKeyboardMarkup]:
    token = sess["token"]
    ranges: List[Tuple[float, Optional[float]]] = sess["ranges"]
    media_name = sess.get("media_name") or "Video"
    dur_s = sess.get("duration")
    notice = sess.get("last_notice") or ""

    dur_line = f" • <code>{_fmt_trim_ts(dur_s)}</code>" if dur_s and dur_s > 0 else ""
    lines = [
        f"╭── {bsc(f'✂️ {BOT_NAME} • INTERACTIVE TRIM INPUT')}",
        f"│ ▸ {sc('File')}: <code>{html.escape(media_name[:52])}</code>{dur_line}",
    ]
    if ranges:
        lines.append(f"│ ▸ {bsc(f'QUEUED RANGES ({len(ranges)})')}:")
        for idx, (s_s, e_s) in enumerate(ranges[:12], start=1):
            end_lbl = _fmt_trim_ts(e_s) if e_s is not None else "END"
            lines.append(f"│   <code>{idx}.</code> <code>{_fmt_trim_ts(s_s)} → {end_lbl}</code>")
        if len(ranges) > 12:
            lines.append(f"│   <i>+{len(ranges) - 12} {sc('more range(s)')}...</i>")
    else:
        lines.append(f"│ ▸ {sc('No timestamps added yet.')}")

    if notice:
        lines.append(f"│ 💬 <i>{html.escape(notice)}</i>")

    lines.extend([
        "│",
        f"│ ✏️ {sc('Send 1 or multiple timestamp ranges now:')}",
        "│ ▸ <code>00:01:00-00:02:30</code>",
        "│ ▸ <code>00:01:00:500-00:02:30:250</code>",
        "│ ▸ <code>00:01:00-00:02:00, 00:05:00-00:06:30</code>",
        f"│ ▸ {sc('Or send')} <code>00:01:00-end</code> {sc('(reply to this message in groups)')}",
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
    ])

    rows = []
    if ranges:
        rows.append([
            btn(f"✂️ Start Trim ({len(ranges)} Clip{'s' if len(ranges) != 1 else ''})", callback_data=f"mtool:trimrgo:{token}", style="success"),
        ])
        rows.append([
            btn("↩️ Undo Last", callback_data=f"mtool:trimrundo:{token}", style="primary"),
            btn("🗑 Clear All", callback_data=f"mtool:trimrclr:{token}", style="danger"),
        ])
    rows.append([
        btn("✖️ Cancel", callback_data=f"mtool:trimrcancel:{token}", style="danger"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def prompt_trim_ranges_input(
    status_msg: Message,
    origin_msg: Message,
    media_name: str = "Video",
    duration: Optional[float] = None,
    timeout: int = 240,
) -> Tuple[Optional[List[Tuple[float, Optional[float]]]], Message]:
    """
    Open an interactive menu asking the user to send 1 or more trim timestamp ranges.
    Returns (ranges_list_or_None, active_panel_msg).
    """
    if not origin_msg or not origin_msg.chat:
        return None, status_msg

    uid = origin_msg.from_user.id if origin_msg.from_user else origin_msg.chat.id
    key = (origin_msg.chat.id, uid)

    old = _TRIM_RANGE_SESSIONS.pop(key, None)
    if old:
        _TRIM_RANGE_BY_TOKEN.pop(old.get("token", ""), None)
        old["action"] = "cancel"
        old["event"].set()

    token = secrets.token_hex(6)
    ev = asyncio.Event()
    sess = {
        "kind": "range",
        "token": token,
        "key": key,
        "uid": uid,
        "chat_id": origin_msg.chat.id,
        "thread_id": getattr(origin_msg, "message_thread_id", None),
        "media_name": media_name,
        "duration": duration,
        "ranges": [],
        "origin_msg": origin_msg,
        "panel_msg": status_msg,
        "event": ev,
        "lock": asyncio.Lock(),
        "action": "cancel",
        "last_notice": "",
        "expires": time.time() + timeout,
    }
    _TRIM_RANGE_SESSIONS[key] = sess
    _TRIM_RANGE_BY_TOKEN[token] = key
    LOGGER.info(f"Trim range input menu opened: token={token} key={key}")

    text, kb = _render_trim_range_panel(sess)
    await _safe_edit_or_send(sess, text, kb, fallback_msg=origin_msg)

    try:
        while not ev.is_set():
            rem = sess["expires"] - time.time()
            if rem <= 0:
                break
            try:
                await asyncio.wait_for(ev.wait(), timeout=min(rem, 30.0))
            except asyncio.TimeoutError:
                continue
    finally:
        if _TRIM_RANGE_SESSIONS.get(key) is sess:
            _TRIM_RANGE_SESSIONS.pop(key, None)
        _TRIM_RANGE_BY_TOKEN.pop(token, None)

    active_panel = sess.get("panel_msg") or status_msg
    if sess.get("action") == "go" and sess["ranges"]:
        return list(sess["ranges"]), active_panel
    return None, active_panel


# =====================================================================
# 2. Pre-Upload Trimmed Clips Selector & Rename/Edit Menu
# =====================================================================

def _render_trim_rename_panel(sess: dict) -> Tuple[str, InlineKeyboardMarkup]:
    clips = sess["clips"]
    token = sess["token"]
    total = len(clips)
    selected = sess.setdefault("selected", set(range(1, total + 1)))
    per_page = 6
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = max(0, min(int(sess.get("page", 0)), total_pages - 1))
    sess["page"] = page
    awaiting_idx = sess.get("awaiting_clip_idx")
    notice = sess.get("last_notice") or ""

    start_i = page * per_page
    chunk = clips[start_i : start_i + per_page]
    page_hdr = f" ({sc('Page')} {page + 1}/{total_pages})" if total_pages > 1 else ""
    sel_count = sum(1 for i in range(1, total + 1) if i in selected)

    lines = [
        f"╭── {bsc(f'✂️ {BOT_NAME} • TRIMMED CLIPS ({sel_count}/{total} SELECTED)')}{page_hdr}",
    ]
    for idx, cl in enumerate(chunk, start=start_i + 1):
        sz_s = _humanbytes(cl.get("size", 0))
        rng_s = cl.get("range_lbl") or ""
        meta = f" (<code>{html.escape(rng_s)}</code> • <code>{sz_s}</code>)" if rng_s else f" (<code>{sz_s}</code>)"
        sel_mark = "✅" if idx in selected else "⬜"
        renamed_mark = " ✏️" if cl["name"] != cl["default_name"] else ""
        active_mark = " 👉" if awaiting_idx == idx else ""
        disp_nm = cl["name"] if len(cl["name"]) <= 55 else (cl["name"][:52] + "...")
        lines.append(f"│ {sel_mark}{active_mark} <code>{idx}.</code> <code>{html.escape(disp_nm)}</code>{renamed_mark}{meta}")

    if notice:
        lines.append(f"│ 💬 <i>{html.escape(notice)}</i>")

    lines.append("│")
    if awaiting_idx is not None and 1 <= awaiting_idx <= total:
        cur_nm = clips[awaiting_idx - 1]["name"]
        lines.extend([
            f"│ ✏️ {bsc(f'EDITING CLIP #{awaiting_idx}')}: <code>{html.escape(cur_nm[:45])}</code>",
            f"│ ▸ {sc('Send the new filename now (extension optional, e.g. .mp4 / .mkv).')}",
            f"│ ▸ <i>{sc('In groups, reply directly to this message.')}</i>",
        ])
    else:
        lines.extend([
            f"│ ▸ {sc('Tap ✅/⬜ to select clips • Tap ✏️ to edit a clip name • Or send:')}",
            "│ <code>1. Episode 01.mkv</code>",
            "│ <code>2. Episode 02.mp4</code>",
            f"│ <i>{sc('3 clips upload simultaneously • Tap Upload Selected when ready.')}</i>",
        ])
    lines.append(f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>")

    rows = []
    # Per-clip Selector + Rename/Edit buttons (2 clean buttons per clip row)
    for idx, cl in enumerate(chunk, start=start_i + 1):
        is_sel = idx in selected
        is_active = awaiting_idx == idx
        short_nm = cl["name"][:14] + ("…" if len(cl["name"]) > 14 else "")
        sel_lbl = f"{'✅' if is_sel else '⬜'} #{idx} {short_nm}"
        ren_lbl = f"👉 Editing #{idx}" if is_active else f"✏️ Edit #{idx}"
        rows.append([
            btn(sel_lbl, callback_data=f"mtool:trimsel:{token}:{idx}", style="success" if is_sel else "primary"),
            btn(ren_lbl, callback_data=f"mtool:trimedit:{token}:{idx}", style="success" if is_active else "primary"),
        ])

    if awaiting_idx is not None and 1 <= awaiting_idx <= total:
        rows.append([
            btn(f"↩️ Cancel Edit #{awaiting_idx}", callback_data=f"mtool:trimeditclr:{token}", style="danger"),
        ])

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(btn("⬅️ Prev", callback_data=f"mtool:trimpage:{token}:{page - 1}", style="primary"))
        nav.append(btn(f"📄 {page + 1}/{total_pages}", callback_data="mtool:noop:0"))
        if page + 1 < total_pages:
            nav.append(btn("Next ➡️", callback_data=f"mtool:trimpage:{token}:{page + 1}", style="primary"))
        rows.append(nav)

    # Select All / Deselect All + Reset Names
    if total > 1:
        if sel_count >= total:
            sel_all_btn = btn("⬜ Deselect All", callback_data=f"mtool:trimselclr:{token}", style="danger")
        else:
            sel_all_btn = btn(f"✅ Select All ({total})", callback_data=f"mtool:trimselall:{token}", style="primary")
        rows.append([
            sel_all_btn,
            btn("🔄 Reset Names", callback_data=f"mtool:trimrst:{token}", style="primary"),
        ])
    else:
        rows.append([
            btn("🔄 Reset Name", callback_data=f"mtool:trimrst:{token}", style="primary"),
        ])

    up_lbl = (
        f"🚀 Upload Selected ({sel_count}/{total} Clip{'s' if sel_count != 1 else ''})"
        if sel_count > 0
        else "🚀 Select Clips to Upload"
    )
    rows.append([
        btn(up_lbl, callback_data=f"mtool:trimup:{token}", style="success"),
        btn("✖️ Cancel", callback_data=f"mtool:trimcancel:{token}", style="danger"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def _safe_edit_panel(sess: dict, fallback_msg: Optional[Message] = None) -> bool:
    """Update the trim rename menu message cleanly."""
    text, kb = _render_trim_rename_panel(sess)
    return await _safe_edit_or_send(sess, text, kb, fallback_msg=fallback_msg)


async def prompt_trim_rename_before_upload(
    status_msg: Message,
    origin_msg: Message,
    clips: List[dict],
    timeout: int = 300,
    panel_ref: Optional[dict] = None,
) -> Optional[List[dict]]:
    """
    Display all trimmed clips in exact serial order (1..N) with interactive selector & rename/edit buttons
    plus bulk serial text rename before uploading begins.

    Returns the ordered list of selected clip dicts on upload confirmation/timeout, or None if cancelled.
    If `panel_ref` dict is provided, `panel_ref["msg"]` is updated with the final active menu message.
    """
    if not clips or not origin_msg or not origin_msg.chat:
        return clips

    uid = origin_msg.from_user.id if origin_msg.from_user else origin_msg.chat.id
    key = (origin_msg.chat.id, uid)

    # Cancel any stale session for this user/chat
    old = _TRIM_RENAME_SESSIONS.pop(key, None)
    if old:
        _TRIM_RENAME_BY_TOKEN.pop(old.get("token", ""), None)
        old["action"] = "cancel"
        old["event"].set()

    for cl in clips:
        cl.setdefault("default_name", cl["name"])

    token = secrets.token_hex(6)
    ev = asyncio.Event()
    sess = {
        "kind": "rename",
        "token": token,
        "key": key,
        "uid": uid,
        "chat_id": origin_msg.chat.id,
        "thread_id": getattr(origin_msg, "message_thread_id", None),
        "clips": clips,
        "selected": set(range(1, len(clips) + 1)),
        "origin_msg": origin_msg,
        "panel_msg": status_msg,
        "event": ev,
        "lock": asyncio.Lock(),
        "action": "upload",
        "page": 0,
        "awaiting_clip_idx": None,
        "last_notice": "",
        "expires": time.time() + timeout,
    }
    _TRIM_RENAME_SESSIONS[key] = sess
    _TRIM_RENAME_BY_TOKEN[token] = key
    LOGGER.info(f"Trim menu opened: token={token} key={key} clips={len(clips)}")

    await _safe_edit_panel(sess, fallback_msg=origin_msg)

    try:
        while not ev.is_set():
            rem = sess["expires"] - time.time()
            if rem <= 0:
                break
            try:
                await asyncio.wait_for(ev.wait(), timeout=min(rem, 30.0))
            except asyncio.TimeoutError:
                continue
    finally:
        if _TRIM_RENAME_SESSIONS.get(key) is sess:
            _TRIM_RENAME_SESSIONS.pop(key, None)
        _TRIM_RENAME_BY_TOKEN.pop(token, None)
        if panel_ref is not None and sess.get("panel_msg") is not None:
            panel_ref["msg"] = sess["panel_msg"]

    if sess.get("action") == "cancel":
        return None

    selected_idxs = sess.get("selected") or set(range(1, len(clips) + 1))
    chosen = []
    for idx, cl in enumerate(sess["clips"], start=1):
        if idx in selected_idxs:
            chosen.append(cl)
        else:
            p = cl.get("path")
            if p and os.path.isfile(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
    return chosen if chosen else None


def _find_active_session(store: Dict[Tuple[int, int], dict], message: Message) -> Optional[dict]:
    if not message or not message.chat:
        return None
    if message.from_user and getattr(message.from_user, "is_bot", False):
        return None
    uid = message.from_user.id if message.from_user else message.chat.id
    key = (message.chat.id, uid)
    sess = store.get(key)
    if sess:
        return sess
    for (_cid, _uid), cand in list(store.items()):
        if _uid == uid and time.time() <= cand.get("expires", 0):
            return cand
    return None


async def handle_trim_rename_text(message: Message) -> bool:
    """
    Consume a user's text input for either:
      1. Active interactive trim-range input menu (/trim or /dl -trim without timestamps), OR
      2. Active pre-upload trim rename/edit menu (targeted clip, numbered batch, or line-by-line).
    Returns True if consumed, False otherwise.
    """
    if not message or not message.chat:
        return False
    if message.from_user and getattr(message.from_user, "is_bot", False):
        return False
    raw_text = (message.text or message.caption or "").strip()
    if not raw_text or raw_text.startswith("/"):
        return False

    # 1. Check interactive trim-range input session first
    rsess = _find_active_session(_TRIM_RANGE_SESSIONS, message)
    if rsess:
        if time.time() > rsess.get("expires", 0):
            _TRIM_RANGE_SESSIONS.pop(rsess.get("key"), None)
            _TRIM_RANGE_BY_TOKEN.pop(rsess.get("token", ""), None)
        else:
            async with rsess["lock"]:
                parsed_ranges = parse_trim_ranges_from_str(raw_text)
                if not parsed_ranges:
                    rsess["last_notice"] = "Invalid timestamp format! Try: 00:01:00-00:02:30"
                    rsess["expires"] = time.time() + 240
                    text, kb = _render_trim_range_panel(rsess)
                    await _safe_edit_or_send(rsess, text, kb, fallback_msg=message)
                    await _safe_delete_msg(message)
                    return True
                rsess["ranges"].extend(parsed_ranges)
                rsess["last_notice"] = f"Added {len(parsed_ranges)} range(s)! Send more or tap Start Trim."
                rsess["expires"] = time.time() + 240
                text, kb = _render_trim_range_panel(rsess)
                edited = await _safe_edit_or_send(rsess, text, kb, fallback_msg=message)
                if edited:
                    await _safe_delete_msg(message)
                return True

    # 2. Check pre-upload trim rename/edit session
    sess = _find_active_session(_TRIM_RENAME_SESSIONS, message)
    if not sess:
        return False
    if time.time() > sess.get("expires", 0):
        _TRIM_RENAME_SESSIONS.pop(sess.get("key"), None)
        _TRIM_RENAME_BY_TOKEN.pop(sess.get("token", ""), None)
        return False

    raw_lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    if not raw_lines:
        return False

    async with sess["lock"]:
        clips = sess["clips"]
        total = len(clips)
        updated = 0
        awaiting_idx = sess.get("awaiting_clip_idx")
        notice = ""

        # Priority 1: User explicitly tapped "✏️ Edit #N" and sent a single-line name -> ALWAYS rename #N
        # (even if the filename starts with a number like "1 Piece.mkv" or "2 Fast.mp4"!)
        if awaiting_idx is not None and 1 <= awaiting_idx <= total and len(raw_lines) == 1:
            cl = clips[awaiting_idx - 1]
            orig_ext = os.path.splitext(cl["default_name"])[1] or ".mkv"
            new_name = _sanitize_trim_name(raw_lines[0], orig_ext)
            if new_name:
                cl["name"] = new_name
                updated = 1
                notice = f"Renamed #{awaiting_idx} → {new_name[:42]}"
            else:
                notice = f"Invalid filename for Clip #{awaiting_idx}."
            sess["awaiting_clip_idx"] = None
        else:
            numbered_matches = []
            for ln in raw_lines:
                m = _SERIAL_LINE_RE.match(ln)
                if m:
                    serial_no = int(m.group(1))
                    if 1 <= serial_no <= total:
                        numbered_matches.append((serial_no, m.group(2).strip()))

            if numbered_matches:
                for serial_no, raw_name in numbered_matches:
                    cl = clips[serial_no - 1]
                    orig_ext = os.path.splitext(cl["default_name"])[1] or ".mkv"
                    new_name = _sanitize_trim_name(raw_name, orig_ext)
                    if new_name:
                        cl["name"] = new_name
                        updated += 1
                if updated == 1:
                    s_no = numbered_matches[0][0]
                    notice = f"Renamed #{s_no} → {clips[s_no - 1]['name'][:42]}"
                elif updated > 1:
                    notice = f"Renamed {updated} clip(s)!"
                sess["awaiting_clip_idx"] = None
            else:
                for idx, raw_name in enumerate(raw_lines):
                    if idx >= total:
                        break
                    cl = clips[idx]
                    orig_ext = os.path.splitext(cl["default_name"])[1] or ".mkv"
                    new_name = _sanitize_trim_name(raw_name, orig_ext)
                    if new_name:
                        cl["name"] = new_name
                        updated += 1
                if updated == 1:
                    notice = f"Renamed #1 → {clips[0]['name'][:42]}"
                elif updated > 1:
                    notice = f"Renamed {updated} clip(s)!"
                sess["awaiting_clip_idx"] = None

        if updated <= 0 and not notice:
            return False

        sess["last_notice"] = notice
        sess["expires"] = time.time() + 300
        edited = await _safe_edit_panel(sess, fallback_msg=message)
        if edited:
            await _safe_delete_msg(message)
        return True


async def handle_trim_rename_callback(cb: CallbackQuery, action: str, token: str):
    """Handle all `mtool:trim*` callbacks for both trim-range input and clip rename/selector menus."""
    try:
        # 1. Interactive trim-range input menu callbacks
        if action in ("trimrgo", "trimrundo", "trimrclr", "trimrcancel"):
            rkey = _TRIM_RANGE_BY_TOKEN.get(token)
            rsess = _TRIM_RANGE_SESSIONS.get(rkey) if rkey else None
            if not rsess or rsess.get("token") != token:
                await _safe_answer_cb(cb, "⏳ Trim input session expired.", show_alert=True)
                return
            if cb.from_user and cb.from_user.id != rsess["uid"]:
                await _safe_answer_cb(cb, "Only the requester can control this trim menu.", show_alert=True)
                return

            async with rsess["lock"]:
                if getattr(cb, "message", None) is not None:
                    rsess["panel_msg"] = cb.message

                if action == "trimrgo":
                    if not rsess["ranges"]:
                        await _safe_answer_cb(cb, "⚠️ Send at least 1 timestamp range first!", show_alert=True)
                        return
                    rsess["action"] = "go"
                    await _safe_answer_cb(cb, f"✂️ Starting trim for {len(rsess['ranges'])} clip(s)!")
                    rsess["event"].set()
                    return

                if action == "trimrundo":
                    if rsess["ranges"]:
                        rsess["ranges"].pop()
                        rsess["last_notice"] = "Removed last range."
                        await _safe_answer_cb(cb, "↩️ Removed last range.")
                    else:
                        await _safe_answer_cb(cb, "No ranges to undo.")
                    rsess["expires"] = time.time() + 240
                    text, kb = _render_trim_range_panel(rsess)
                    await _safe_edit_or_send(rsess, text, kb)
                    return

                if action == "trimrclr":
                    rsess["ranges"].clear()
                    rsess["last_notice"] = "Cleared all ranges."
                    rsess["expires"] = time.time() + 240
                    await _safe_answer_cb(cb, "🗑 Cleared all ranges.")
                    text, kb = _render_trim_range_panel(rsess)
                    await _safe_edit_or_send(rsess, text, kb)
                    return

                if action == "trimrcancel":
                    rsess["action"] = "cancel"
                    await _safe_answer_cb(cb, "✖️ Trim cancelled.")
                    await _safe_edit_or_send(rsess, f"✖️ {bsc(f'{BOT_NAME} • TRIM CANCELLED.')}", None)
                    rsess["event"].set()
                    return

        # 2. Pre-upload trim rename/selector menu callbacks
        key = _TRIM_RENAME_BY_TOKEN.get(token)
        sess = _TRIM_RENAME_SESSIONS.get(key) if key else None
        if not sess or sess.get("token") != token:
            await _safe_answer_cb(cb, "⏳ Trim menu session expired.", show_alert=True)
            return
        if cb.from_user and cb.from_user.id != sess["uid"]:
            await _safe_answer_cb(cb, "Only the requester can control this trim menu.", show_alert=True)
            return

        async with sess["lock"]:
            if getattr(cb, "message", None) is not None:
                sess["panel_msg"] = cb.message

            total = len(sess["clips"])
            selected = sess.setdefault("selected", set(range(1, total + 1)))

            if action == "trimup":
                sel_cnt = sum(1 for i in range(1, total + 1) if i in selected)
                if sel_cnt <= 0:
                    await _safe_answer_cb(cb, "⚠️ Select at least 1 clip first (or tap Select All)!", show_alert=True)
                    return
                sess["action"] = "upload"
                sess["awaiting_clip_idx"] = None
                await _safe_answer_cb(cb, f"🚀 Uploading {sel_cnt} clip(s) — 3 simultaneously!")
                await _safe_edit_or_send(
                    sess,
                    f"🚀 {bsc(f'{BOT_NAME} • PREPARING {sel_cnt} CLIPS FOR 3X PARALLEL UPLOAD...')}",
                    None,
                )
                sess["event"].set()
                return

            if action == "trimcancel":
                sess["action"] = "cancel"
                sess["awaiting_clip_idx"] = None
                await _safe_answer_cb(cb, "✖️ Trim upload cancelled.")
                await _safe_edit_or_send(
                    sess,
                    f"✖️ {bsc(f'{BOT_NAME} • TRIM UPLOAD CANCELLED.')}",
                    None,
                )
                sess["event"].set()
                return

            if action == "trimsel":
                data_str = cb.data.decode("utf-8", errors="ignore") if isinstance(cb.data, bytes) else str(cb.data or "")
                parts = data_str.split(":")
                clip_idx = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
                if 1 <= clip_idx <= total:
                    if clip_idx in selected:
                        selected.remove(clip_idx)
                        sess["last_notice"] = f"Deselected Clip #{clip_idx} ({len(selected)}/{total})"
                        await _safe_answer_cb(cb, f"⬜ Deselected Clip #{clip_idx} ({len(selected)}/{total})")
                    else:
                        selected.add(clip_idx)
                        sess["last_notice"] = f"Selected Clip #{clip_idx} ({len(selected)}/{total})"
                        await _safe_answer_cb(cb, f"✅ Selected Clip #{clip_idx} ({len(selected)}/{total})")
                    sess["expires"] = time.time() + 300
                    await _safe_edit_panel(sess)
                else:
                    await _safe_answer_cb(cb, "Clip not found.", show_alert=True)
                return

            if action == "trimselall":
                sess["selected"] = set(range(1, total + 1))
                sess["last_notice"] = f"Selected all {total} clips."
                sess["expires"] = time.time() + 300
                await _safe_answer_cb(cb, f"✅ Selected all {total} clips!")
                await _safe_edit_panel(sess)
                return

            if action == "trimselclr":
                sess["selected"] = set()
                sess["last_notice"] = "Deselected all clips."
                sess["expires"] = time.time() + 300
                await _safe_answer_cb(cb, "⬜ Deselected all clips.")
                await _safe_edit_panel(sess)
                return

            if action == "trimedit":
                data_str = cb.data.decode("utf-8", errors="ignore") if isinstance(cb.data, bytes) else str(cb.data or "")
                parts = data_str.split(":")
                clip_idx = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
                if 1 <= clip_idx <= total:
                    if sess.get("awaiting_clip_idx") == clip_idx:
                        sess["awaiting_clip_idx"] = None
                        sess["last_notice"] = f"Cancelled edit for Clip #{clip_idx}."
                        await _safe_answer_cb(cb, f"Cancelled edit for Clip #{clip_idx}.")
                    else:
                        sess["awaiting_clip_idx"] = clip_idx
                        sess["last_notice"] = ""
                        await _safe_answer_cb(cb, f"✏️ Send new name for Clip #{clip_idx} now (extension optional).")
                    sess["expires"] = time.time() + 300
                    await _safe_edit_panel(sess)
                else:
                    await _safe_answer_cb(cb, "Clip not found.", show_alert=True)
                return

            if action == "trimeditclr":
                sess["awaiting_clip_idx"] = None
                sess["last_notice"] = "Edit mode cancelled."
                sess["expires"] = time.time() + 300
                await _safe_answer_cb(cb, "↩️ Edit mode cancelled.")
                await _safe_edit_panel(sess)
                return

            if action == "trimrst":
                for cl in sess["clips"]:
                    cl["name"] = cl["default_name"]
                sess["awaiting_clip_idx"] = None
                sess["last_notice"] = "Names reset to defaults."
                sess["expires"] = time.time() + 300
                await _safe_answer_cb(cb, "🔄 Names reset to defaults.")
                await _safe_edit_panel(sess)
                return

            if action == "trimpage":
                data_str = cb.data.decode("utf-8", errors="ignore") if isinstance(cb.data, bytes) else str(cb.data or "")
                parts = data_str.split(":")
                new_page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
                sess["page"] = new_page
                sess["expires"] = time.time() + 300
                await _safe_answer_cb(cb)
                await _safe_edit_panel(sess)
                return

            await _safe_answer_cb(cb)
    except Exception as e:
        LOGGER.error(f"Trim callback error ({action}): {e}")
        await _safe_answer_cb(cb, f"Error: {str(e)[:120]}", show_alert=True)


async def apply_trim_clip_rename(clip: dict) -> str:
    """
    Apply the user's chosen filename & extension to a trimmed clip right before uploading.
    Losslessly remuxes when changing video container extension (e.g. .mkv -> .mp4); otherwise renames instantly.
    """
    src_path = clip["path"]
    target_name = clip["name"]
    if not src_path or not os.path.isfile(src_path):
        return src_path

    cur_dir = os.path.dirname(src_path)
    cur_name = os.path.basename(src_path)
    if target_name == cur_name:
        return src_path

    dst_path = os.path.join(cur_dir, target_name)
    if os.path.exists(dst_path) and os.path.abspath(dst_path) != os.path.abspath(src_path):
        sub_dir = os.path.join(cur_dir, f"ren_{secrets.token_hex(3)}")
        os.makedirs(sub_dir, exist_ok=True)
        dst_path = os.path.join(sub_dir, target_name)

    src_ext = os.path.splitext(cur_name)[1].lower()
    dst_ext = os.path.splitext(target_name)[1].lower()

    if src_ext != dst_ext and src_ext in _VIDEO_REMUX_EXTS and dst_ext in _VIDEO_REMUX_EXTS:
        cmd = [
            "ffmpeg", "-hide_banner", "-y",
            "-i", src_path,
            "-map", "0:V?", "-map", "0:a?", "-map", "0:s?",
            "-c", "copy", "-max_interleave_delta", "0", "-ignore_unknown",
        ]
        if dst_ext in (".mp4", ".mov", ".m4v"):
            cmd += ["-movflags", "+faststart"]
        cmd.append(dst_path)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        await proc.communicate()
        if proc.returncode == 0 and os.path.isfile(dst_path) and os.path.getsize(dst_path) > 0:
            try:
                os.remove(src_path)
            except OSError:
                pass
            clip["path"] = dst_path
            return dst_path
        if dst_ext in (".mp4", ".mov", ".m4v"):
            if os.path.isfile(dst_path):
                try:
                    os.remove(dst_path)
                except OSError:
                    pass
            cmd2 = [
                "ffmpeg", "-hide_banner", "-y",
                "-i", src_path,
                "-map", "0:V?", "-map", "0:a?",
                "-c", "copy", "-movflags", "+faststart",
                dst_path,
            ]
            proc2 = await asyncio.create_subprocess_exec(
                *cmd2,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc2.communicate()
            if proc2.returncode == 0 and os.path.isfile(dst_path) and os.path.getsize(dst_path) > 0:
                try:
                    os.remove(src_path)
                except OSError:
                    pass
                clip["path"] = dst_path
                return dst_path
        if os.path.isfile(dst_path):
            try:
                os.remove(dst_path)
            except OSError:
                pass

    os.rename(src_path, dst_path)
    clip["path"] = dst_path
    return dst_path


async def upload_trim_clips_concurrent(
    confirmed_clips: List[dict],
    status_msg: Message,
    upload_coro_factory,
    concurrency: int = 3,
) -> List[tuple]:
    """
    Upload trimmed clips with up to `concurrency` (default 3) simultaneous uploads at max speed,
    rendering a single unified non-blocking 3-slot live progress card so Telegram rate limits
    never stall MTProto transfers.
    """
    total_ready = len(confirmed_clips)
    if total_ready == 0:
        return []

    sem = asyncio.Semaphore(max(1, int(concurrency)))
    active_slots: Dict[int, dict] = {}
    done_count = 0
    fail_count = 0
    results: List[tuple] = [None] * total_ready
    stop_event = asyncio.Event()

    def _render_batch_card() -> str:
        hdr = f"🚀 {BOT_NAME} • UPLOADING {min(concurrency, total_ready)} CLIPS SIMULTANEOUSLY ({done_count}/{total_ready} DONE)"
        lines = [f"╭── {bsc(hdr)}"]
        if active_slots:
            for s_idx in sorted(active_slots.keys()):
                st = active_slots[s_idx]
                pct = st.get("pct", 0.0)
                blocks = 10
                filled = max(0, min(blocks, int(round((pct / 100.0) * blocks))))
                bar = "■" * filled + "□" * (blocks - filled)
                spd = st.get("spd", "Starting...")
                nm = html.escape(st.get("name", f"Clip {s_idx}")[:34])
                lines.append(f"│ ▸ <code>#{s_idx}</code> <code>{nm}</code>")
                lines.append(f"│   <code>[{bar}] {pct:.1f}%</code> • <code>{spd}</code>")
        else:
            lines.append(f"│ ▸ {sc('Preparing next clips...')}")
        if fail_count:
            lines.append(f"│ ▸ {sc('Failed')}: <code>{fail_count}</code>")
        lines.append(f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>")
        return "\n".join(lines)

    async def _card_refresher():
        last_text = ""
        while not stop_event.is_set():
            txt = _render_batch_card()
            if txt != last_text:
                last_text = txt
                try:
                    await status_msg.edit_text(txt, disable_web_page_preview=True)
                except MessageNotModified:
                    pass
                except FloodWait as fw:
                    await asyncio.sleep(min(float(getattr(fw, "value", 3) or 3), 10.0))
                except Exception:
                    pass
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=3.5)
            except asyncio.TimeoutError:
                continue

    async def _upload_one(seq_i: int, cl: dict):
        nonlocal done_count, fail_count
        async with sem:
            final_path = cl["path"]
            final_name = cl["name"]
            start_t = time.time()
            active_slots[seq_i] = {
                "name": final_name,
                "pct": 0.0,
                "spd": "Starting...",
            }

            async def _prog_cb(current, total):
                now = time.time()
                diff = max(0.1, now - start_t)
                pct = (current * 100.0 / total) if total > 0 else 0.0
                spd = f"{_humanbytes(int(current / diff))}/s"
                slot = active_slots.get(seq_i)
                if slot is not None:
                    slot["pct"] = pct
                    slot["spd"] = spd

            try:
                final_path = await apply_trim_clip_rename(cl)
                final_name = os.path.basename(final_path)
                if seq_i in active_slots:
                    active_slots[seq_i]["name"] = final_name
                link = await upload_coro_factory(seq_i, cl, final_path, _prog_cb)
                done_count += 1
                results[seq_i - 1] = (seq_i, cl, final_name, link, None)
            except Exception as ue:
                fail_count += 1
                LOGGER.error(f"Concurrent trim clip {seq_i}/{total_ready} upload failed: {ue}")
                results[seq_i - 1] = (seq_i, cl, final_name, None, str(ue))
            finally:
                active_slots.pop(seq_i, None)
                if final_path and os.path.isfile(final_path):
                    try:
                        os.remove(final_path)
                    except OSError:
                        pass

    refresher = asyncio.create_task(_card_refresher())
    try:
        tasks = [
            asyncio.create_task(_upload_one(seq_i, cl))
            for seq_i, cl in enumerate(confirmed_clips, start=1)
        ]
        await asyncio.gather(*tasks)
    finally:
        stop_event.set()
        try:
            await refresher
        except Exception:
            pass

    return [r for r in results if r is not None]
