import asyncio
import html
import os
import re
import secrets
import time
from typing import Dict, List, Optional, Tuple

from pyrogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from .. import BOT_HANDLE, BOT_NAME, LOGGER
from .ui_style import bsc, btn, sc

# Active pre-upload trim rename sessions keyed by (chat_id, user_id)
_TRIM_RENAME_SESSIONS: Dict[Tuple[int, int], dict] = {}
_TRIM_RENAME_BY_TOKEN: Dict[str, Tuple[int, int]] = {}

_SERIAL_LINE_RE = re.compile(r"^\s*(\d+)\s*(?:[.)\-:]|\s+-\s+)\s*(.+?)\s*$")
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


def _render_trim_rename_panel(sess: dict) -> Tuple[str, InlineKeyboardMarkup]:
    clips = sess["clips"]
    token = sess["token"]
    total = len(clips)
    per_page = 12
    total_pages = max(1, (total + per_page - 1) // per_page)
    page = max(0, min(int(sess.get("page", 0)), total_pages - 1))
    sess["page"] = page

    start_i = page * per_page
    chunk = clips[start_i : start_i + per_page]
    page_hdr = f" ({sc('Page')} {page + 1}/{total_pages})" if total_pages > 1 else ""

    lines = [
        f"╭── {bsc(f'✂️ {BOT_NAME} • TRIMMED CLIPS READY ({total})')}{page_hdr}",
    ]
    for idx, cl in enumerate(chunk, start=start_i + 1):
        sz_s = _humanbytes(cl.get("size", 0))
        rng_s = cl.get("range_lbl") or ""
        meta = f" (<code>{html.escape(rng_s)}</code> • <code>{sz_s}</code>)" if rng_s else f" (<code>{sz_s}</code>)"
        renamed_mark = " ✏️" if cl["name"] != cl["default_name"] else ""
        lines.append(f"│ <code>{idx}.</code> <code>{html.escape(cl['name'])}</code>{renamed_mark}{meta}")

    lines.extend([
        "│",
        f"│ ▸ {sc('Send names with serial numbers (extension optional):')}",
        "│ <code>1. Episode 01.mkv</code>",
        "│ <code>2. Episode 02.mp4</code>",
        f"│ <i>{sc('Or send one name per line in order • Tap Upload All Now when ready.')}</i>",
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
    ])

    rows = []
    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(btn("⬅️ Prev", callback_data=f"mtool:trimpage:{token}:{page - 1}", style="primary"))
        nav.append(btn(f"📄 {page + 1}/{total_pages}", callback_data="mtool:noop:0"))
        if page + 1 < total_pages:
            nav.append(btn("Next ➡️", callback_data=f"mtool:trimpage:{token}:{page + 1}", style="primary"))
        rows.append(nav)

    rows.append([
        btn(f"🚀 Upload All Now ({total} Clip{'s' if total != 1 else ''})", callback_data=f"mtool:trimup:{token}", style="success")
    ])
    rows.append([
        btn("🔄 Reset Names", callback_data=f"mtool:trimrst:{token}", style="primary"),
        btn("✖️ Cancel", callback_data=f"mtool:trimcancel:{token}", style="danger"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def prompt_trim_rename_before_upload(
    status_msg: Message,
    origin_msg: Message,
    clips: List[dict],
    timeout: int = 300,
) -> Optional[List[dict]]:
    """
    Display all trimmed clips in exact serial order (1..N) and let the user rename any or all
    clips (with or without extension) before sequential uploading begins.

    Returns the ordered list of clip dicts on upload confirmation/timeout, or None if cancelled.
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
        "token": token,
        "key": key,
        "uid": uid,
        "chat_id": origin_msg.chat.id,
        "clips": clips,
        "panel_msg": status_msg,
        "event": ev,
        "action": "upload",
        "page": 0,
        "expires": time.time() + timeout,
    }
    _TRIM_RENAME_SESSIONS[key] = sess
    _TRIM_RENAME_BY_TOKEN[token] = key

    text, kb = _render_trim_rename_panel(sess)
    try:
        await status_msg.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
    except Exception:
        try:
            sess["panel_msg"] = await origin_msg.reply_text(text, reply_markup=kb, disable_web_page_preview=True)
        except Exception as e:
            LOGGER.warning(f"Trim rename panel send failed: {e}")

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

    if sess.get("action") == "cancel":
        return None
    return sess["clips"]


async def handle_trim_rename_text(message: Message) -> bool:
    """
    Consume a user's numbered or line-by-line rename reply for an active trim session.
    Returns True if consumed, False otherwise.
    """
    if not message or not message.from_user or not message.chat or not message.text:
        return False
    key = (message.chat.id, message.from_user.id)
    sess = _TRIM_RENAME_SESSIONS.get(key)
    if not sess:
        return False
    if time.time() > sess.get("expires", 0):
        _TRIM_RENAME_SESSIONS.pop(key, None)
        _TRIM_RENAME_BY_TOKEN.pop(sess.get("token", ""), None)
        return False

    raw_lines = [ln.strip() for ln in message.text.splitlines() if ln.strip()]
    if not raw_lines:
        return False

    clips = sess["clips"]
    total = len(clips)
    updated = 0

    numbered_matches = []
    for ln in raw_lines:
        m = _SERIAL_LINE_RE.match(ln)
        if m:
            numbered_matches.append((int(m.group(1)), m.group(2).strip()))

    if numbered_matches:
        for serial_no, raw_name in numbered_matches:
            if 1 <= serial_no <= total:
                cl = clips[serial_no - 1]
                orig_ext = os.path.splitext(cl["default_name"])[1] or ".mkv"
                new_name = _sanitize_trim_name(raw_name, orig_ext)
                if new_name:
                    cl["name"] = new_name
                    updated += 1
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

    if updated <= 0:
        return False

    sess["expires"] = time.time() + 300
    text, kb = _render_trim_rename_panel(sess)
    panel = sess.get("panel_msg")
    try:
        if panel is not None:
            await panel.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
    except Exception:
        try:
            sess["panel_msg"] = await message.reply_text(text, reply_markup=kb, disable_web_page_preview=True)
        except Exception:
            pass
    try:
        await message.delete()
    except Exception:
        pass
    return True


async def handle_trim_rename_callback(cb: CallbackQuery, action: str, token: str):
    key = _TRIM_RENAME_BY_TOKEN.get(token)
    sess = _TRIM_RENAME_SESSIONS.get(key) if key else None
    if not sess or sess.get("token") != token:
        await cb.answer("⏳ Trim rename session expired.", show_alert=True)
        return
    if cb.from_user.id != sess["uid"]:
        await cb.answer("Only the requester can control this trim list.", show_alert=True)
        return

    if action == "trimup":
        sess["action"] = "upload"
        await cb.answer("🚀 Uploading trimmed clips in sequence...")
        sess["event"].set()
        return

    if action == "trimcancel":
        sess["action"] = "cancel"
        await cb.answer("✖️ Trim upload cancelled.")
        sess["event"].set()
        return

    if action == "trimrst":
        for cl in sess["clips"]:
            cl["name"] = cl["default_name"]
        sess["expires"] = time.time() + 300
        text, kb = _render_trim_rename_panel(sess)
        await cb.answer("🔄 Names reset to defaults.")
        try:
            await cb.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
        except Exception:
            pass
        return

    if action == "trimpage":
        parts = cb.data.split(":")
        new_page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
        sess["page"] = new_page
        sess["expires"] = time.time() + 300
        text, kb = _render_trim_rename_panel(sess)
        await cb.answer()
        try:
            await cb.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
        except Exception:
            pass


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
    # Prevent clobbering another clip in the same folder if user gave two clips the exact same name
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
            "-map", "0:v?", "-map", "0:a?", "-map", "0:s?",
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
        # Retry without subtitle streams if MP4 container rejects MKV ASS/PGS subs
        if dst_ext in (".mp4", ".mov", ".m4v"):
            if os.path.isfile(dst_path):
                try:
                    os.remove(dst_path)
                except OSError:
                    pass
            cmd2 = [
                "ffmpeg", "-hide_banner", "-y",
                "-i", src_path,
                "-map", "0:v?", "-map", "0:a?",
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

    `upload_coro_factory(seq_i, clip, final_path, progress_cb)` -> awaitable returning upload link.
    Returns results sorted in exact serial order: [(seq_i, clip, final_name, link, err_str_or_None), ...]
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
