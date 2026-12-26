import asyncio
import hashlib
import html
import math
import os
import re
import shutil
import time

from pyrogram import enums
from pyrogram.errors import BadRequest, InputUserDeactivated, PeerIdInvalid, UserIsBlocked

from ... import BOT_HANDLE, BOT_NAME, LOGGER, app, download_dir, log
from ..database.access_db import db
from ..display_progress import TimeFormatter, _render_standalone_bar, humanbytes, progress_for_pyrogram
from ..task_tracker import update_task
from ..encoding import get_codec, get_duration, get_thumbnail, get_width_height
from ..languages import extract_audio_languages
from ..ui_style import bsc, sc
from ..user_session import TWO_GB_LIMIT_BYTES, get_session_info, get_user_client

_BOLD_TAG_RE = re.compile(r"</?(?:b|strong)\s*>", re.IGNORECASE)

# Telegram Premium max upload is 4000 MiB; split anything >= 3950 MiB into ~3800 MiB lossless parts
FOUR_GB_LIMIT_BYTES = 3950 * 1024 * 1024
TARGET_SPLIT_4GB_BYTES = 3800 * 1024 * 1024
TARGET_SPLIT_2GB_BYTES = 1900 * 1024 * 1024
# Route every upload > 20 MB via cbgram + User Session (session_string) MTProto max-speed engine
FAST_SESSION_MIN_BYTES = 20 * 1024 * 1024

_thumb_dl_locks = {}


async def _get_cached_custom_thumb(user_id: int, custom_thumb: str):
    """Download user's custom thumbnail ONCE and reuse from local disk cache (0ms delay on repeat/parallel uploads)."""
    if not custom_thumb:
        return None, False
    cache_dir = os.path.join(download_dir, "thumb_cache")
    os.makedirs(cache_dir, exist_ok=True)
    key_hash = hashlib.md5(f"{user_id}:{custom_thumb}".encode("utf-8", errors="ignore")).hexdigest()[:16]
    cached_path = os.path.join(cache_dir, f"u{user_id}_{key_hash}.jpg")
    if os.path.isfile(cached_path) and os.path.getsize(cached_path) > 0:
        return cached_path, True
    lock = _thumb_dl_locks.setdefault(cached_path, asyncio.Lock())
    async with lock:
        if os.path.isfile(cached_path) and os.path.getsize(cached_path) > 0:
            return cached_path, True
        try:
            dl = await app.download_media(custom_thumb, file_name=cached_path)
            if dl and os.path.isfile(dl) and os.path.getsize(dl) > 0:
                return dl, True
        except Exception as e:
            LOGGER.warning(f"Custom thumbnail download failed, falling back to auto-thumb: {e}")
    return None, False


async def _resolve_upload_limit() -> tuple[int, int, str]:
    """
    Dynamically determine active Telegram upload limit:
      - Premium User Session + Log/Dump Channel configured -> 4GB limit (split into ~3.8GB parts)
      - Standard Bot / non-Premium session -> 2GB limit (split into ~1.9GB parts)
    """
    targets = await _get_target_channels()
    sess_info = await get_session_info()
    if sess_info.get("has_saved") and targets:
        uc = await get_user_client()
        if uc is not None:
            sess_info = await get_session_info()
            if sess_info.get("is_premium"):
                return FOUR_GB_LIMIT_BYTES, TARGET_SPLIT_4GB_BYTES, "4GB"
    return TWO_GB_LIMIT_BYTES, TARGET_SPLIT_2GB_BYTES, "2GB"


async def _split_large_file_lossless(
    file_path: str,
    msg,
    target_part_bytes: int = TARGET_SPLIT_4GB_BYTES,
    limit_label: str = "4GB",
) -> list[str]:
    """
    Losslessly split any file exceeding the active upload limit (2GB or 4GB) into playable parts named:
      {original_name} -part 01.ext, {original_name} -part 02.ext, ...
    Strictly uses FFmpeg -c copy (zero re-encoding); falls back to binary chunk split for non-video files.
    """
    file_size = os.path.getsize(file_path)
    n_parts = max(2, math.ceil(file_size / target_part_bytes))
    parent_dir = os.path.dirname(os.path.abspath(file_path))
    split_dir = os.path.join(parent_dir, f"split_{int(time.time())}")
    os.makedirs(split_dir, exist_ok=True)

    base, ext = os.path.splitext(os.path.basename(file_path))
    ext = ext or ".mkv"
    total_dur = get_duration(file_path) or 0

    split_start = time.time()
    try:
        update_task(stage=f"Splitting (>{limit_label})", percent=0.0, processed="0 B", total=humanbytes(file_size), speed="Lossless", eta="Calculating...")
        await msg.edit_text(
            _render_standalone_bar(
                f"SPLITTING >{limit_label} ({n_parts} PARTS)",
                0.0,
                f"Part 0/{n_parts}",
                humanbytes(file_size),
                "Lossless Copy",
                "0s",
                "Calculating...",
            )
        )
    except Exception:
        pass

    parts = []
    if total_dur > 0:
        seg_dur = total_dur / float(n_parts)
        for idx in range(1, n_parts + 1):
            start_s = seg_dur * (idx - 1)
            part_name = f"{base} -part {idx:02d}{ext}"
            part_path = os.path.join(split_dir, part_name)
            cmd = [
                "ffmpeg", "-hide_banner", "-y",
                "-ss", f"{start_s:.3f}",
            ]
            if idx < n_parts:
                cmd += ["-t", f"{seg_dur:.3f}"]
            cmd += [
                "-i", file_path,
                "-map", "0:v", "-map", "0:a?", "-map", "0:s?",
                "-c", "copy",
                "-max_interleave_delta", "0",
                "-avoid_negative_ts", "make_zero",
                "-ignore_unknown",
                part_path,
            ]
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
            if proc.returncode == 0 and os.path.isfile(part_path) and os.path.getsize(part_path) > 0:
                parts.append(part_path)
                sp_pct = min(100.0, (idx / float(n_parts)) * 100.0)
                sp_el = time.time() - split_start
                update_task(stage=f"Splitting ({idx}/{n_parts})", percent=sp_pct, elapsed=TimeFormatter(sp_el))
                try:
                    await msg.edit_text(
                        _render_standalone_bar(
                            f"SPLITTING >{limit_label} (PART {idx}/{n_parts})",
                            sp_pct,
                            f"Part {idx}/{n_parts}",
                            humanbytes(file_size),
                            "Lossless Copy",
                            TimeFormatter(sp_el),
                            "0s" if idx == n_parts else "Processing...",
                        )
                    )
                except Exception:
                    pass
            else:
                # If FFmpeg segment split fails on any part, clean up and fall back to binary split
                shutil.rmtree(split_dir, ignore_errors=True)
                os.makedirs(split_dir, exist_ok=True)
                parts = []
                break

    if not parts:
        # Clean binary split fallback for non-video >4GB archives/documents
        chunk_size = target_part_bytes
        buf_size = 8 * 1024 * 1024
        with open(file_path, "rb") as src_f:
            idx = 1
            while True:
                part_name = f"{base} -part {idx:02d}{ext}"
                part_path = os.path.join(split_dir, part_name)
                written = 0
                with open(part_path, "wb") as dst_f:
                    while written < chunk_size:
                        to_read = min(buf_size, chunk_size - written)
                        chunk = src_f.read(to_read)
                        if not chunk:
                            break
                        dst_f.write(chunk)
                        written += len(chunk)
                if written == 0:
                    try:
                        os.remove(part_path)
                    except OSError:
                        pass
                    break
                parts.append(part_path)
                idx += 1

    return parts


def _safe_html_truncate(text: str, limit: int) -> str:
    """Truncate HTML text cleanly without cutting in the middle of an HTML tag."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    last_lt = cut.rfind("<")
    last_gt = cut.rfind(">")
    if last_lt > last_gt:
        cut = cut[:last_lt]
    return cut


async def _get_target_channels():
    """Return deduplicated list of (optional log channel + enabled dump channels)."""
    targets = []
    try:
        active_log = await db.get_log_channel()
        if active_log is None:
            active_log = log
        if active_log:
            targets.append(int(active_log))
    except Exception:
        if log:
            targets.append(int(log))

    try:
        if await db.get_auto_forward():
            for ch in await db.get_channels_list():
                cid = ch.get("id")
                if cid is not None and int(cid) not in targets:
                    targets.append(int(cid))
    except Exception as e:
        LOGGER.warning(f"Could not read dump channels: {e}")

    return targets


async def _build_upload_caption(user_id: int, new_file: str, filename: str, duration: int, width: int, height: int):
    """
    Build upload caption supporting {filename}, {size}, {duration}, {resolution},
    {codec}, {brand}, {languages} (English), {languagesn} (Native script),
    and per-user Caption Font Bold toggle (entire caption bold when enabled, normal when disabled).
    """
    try:
        tpl = await db.get_user_caption(user_id)
    except Exception:
        tpl = None

    try:
        caption_bold = bool(await db.get_caption_bold(user_id))
    except Exception:
        caption_bold = False

    if not tpl:
        if caption_bold:
            safe_name = html.escape(filename)[:1017]
            return f"<b>{safe_name}</b>", enums.ParseMode.HTML
        return filename[:1024], enums.ParseMode.DISABLED

    try:
        size_str = humanbytes(os.path.getsize(new_file)) if os.path.isfile(new_file) else "0 B"
    except OSError:
        size_str = "0 B"

    dur_str = TimeFormatter(duration) if duration else "0s"
    res_str = f"{width}x{height}" if width and height else "Source"
    try:
        v_codecs = await asyncio.to_thread(get_codec, new_file, "v:0")
        v_raw = v_codecs[0].lower() if v_codecs else ""
        if v_raw in ("hevc", "h265", "libx265"):
            codec_str = "H.265 (HEVC)"
        elif v_raw in ("h264", "avc", "libx264"):
            codec_str = "H.264 (AVC)"
        elif v_raw:
            codec_str = v_raw.upper()
        else:
            codec_str = "H.265 (HEVC)" if (await db.get_hevc(user_id)) else "H.264 (AVC)"
    except Exception:
        codec_str = "H.264 (AVC)"

    try:
        langs_en, langs_native = await asyncio.to_thread(extract_audio_languages, new_file)
    except Exception:
        langs_en, langs_native = "Unknown", "Unknown"

    safe_map = {
        "filename": html.escape(filename),
        "size": size_str,
        "duration": dur_str,
        "resolution": res_str,
        "codec": codec_str,
        "brand": f"{BOT_NAME} ({BOT_HANDLE})",
        "languages": html.escape(langs_en),
        "languagesn": html.escape(langs_native),
    }

    caption = tpl
    for k, v in safe_map.items():
        caption = caption.replace("{" + k + "}", str(v))

    if caption_bold:
        # Strip any inner <b>/<strong> tags so Telegram never closes outer <b> early
        inner = _BOLD_TAG_RE.sub("", caption)
        inner = _safe_html_truncate(inner, 1017)
        return f"<b>{inner}</b>", enums.ParseMode.HTML

    return _safe_html_truncate(caption, 1024), enums.ParseMode.HTML


async def upload_to_tg(new_file, message, msg, _allow_split: bool = True, force_video: bool = False, force_doc: bool = False, progress_callback=None, silent_status: bool = False):
    file_size_check = os.path.getsize(new_file) if os.path.isfile(new_file) else 0
    if _allow_split and file_size_check >= TWO_GB_LIMIT_BYTES:
        # If a User Session is saved but no Log/Dump channel is configured, report the channel error clearly
        sess_info = await get_session_info()
        targets = await _get_target_channels()
        if sess_info.get("has_saved") and not targets:
            err_text = (
                f"╭── {bsc('❌ LOG / DUMP CHANNEL NOT CONFIGURED')}\n"
                f"│ {sc('Cannot use 4GB User Session until a Log Channel or Dump Channel is configured!')}\n"
                f"│ ▸ {sc('Open')} <code>/panel</code> → <b>{sc('Channels & Log')}</b> {sc('to add one first.')}\n"
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
            )
            try:
                await msg.edit_text(err_text)
            except Exception:
                pass
            raise RuntimeError(
                "Log Channel or Dump Channel is not configured! Cannot use User Session until configured in /panel → Channels & Log."
            )

        active_limit, target_part_bytes, limit_label = await _resolve_upload_limit()
        if file_size_check >= active_limit:
            split_parts = await _split_large_file_lossless(
                new_file, msg, target_part_bytes=target_part_bytes, limit_label=limit_label
            )
            split_dir = os.path.dirname(split_parts[0]) if split_parts else None
            last_link = None
            try:
                for idx, part_path in enumerate(split_parts, 1):
                    try:
                        psz = os.path.getsize(part_path) if os.path.isfile(part_path) else 0
                        update_task(stage=f"Uploading Part {idx}/{len(split_parts)}", filename=os.path.basename(part_path), percent=0.0, processed="0 B", total=humanbytes(psz))
                        await msg.edit_text(
                            _render_standalone_bar(
                                f"UPLOADING PART {idx}/{len(split_parts)}",
                                0.0,
                                "0 B",
                                humanbytes(psz),
                                "Starting...",
                                "0s",
                                "Calculating...",
                            )
                        )
                    except Exception:
                        pass
                    last_link = await upload_to_tg(part_path, message, msg, _allow_split=False, force_video=force_video, force_doc=force_doc)
                    if os.path.isfile(part_path):
                        try:
                            os.remove(part_path)
                        except OSError:
                            pass
            finally:
                if split_dir and os.path.isdir(split_dir):
                    shutil.rmtree(split_dir, ignore_errors=True)
            return last_link

    c_time = time.time()
    filename = os.path.basename(new_file)
    user_id = message.from_user.id
    file_size = os.path.getsize(new_file) if os.path.isfile(new_file) else 0

    # Run DB fetches and FFprobe metadata in parallel off the event loop (zero MTProto stall)
    dur_task = asyncio.to_thread(get_duration, new_file)
    wh_task = asyncio.to_thread(get_width_height, new_file)
    thumb_id_task = db.get_thumbnail(user_id)
    as_doc_task = db.get_upload_as_doc(user_id)
    duration_raw, (width, height), custom_thumb, db_as_doc = await asyncio.gather(
        dur_task, wh_task, thumb_id_task, as_doc_task
    )
    duration = duration_raw or 0

    thumb, thumb_is_cached = await _get_cached_custom_thumb(user_id, custom_thumb)
    if not thumb:
        thumb = await asyncio.to_thread(get_thumbnail, new_file, download_dir, duration / 4 if duration > 0 else 0)
        thumb_is_cached = False

    caption, parse_mode = await _build_upload_caption(user_id, new_file, filename, duration, width, height)
    as_doc = True if force_doc else (False if force_video else (db_as_doc is True))

    # Every upload > 20 MB routes via User Session (session_string) + cbgram + MTProto max-speed engine
    use_fast_session = False
    if file_size >= TWO_GB_LIMIT_BYTES:
        use_fast_session = True
    elif file_size > FAST_SESSION_MIN_BYTES:
        try:
            _uc, _tgts = await asyncio.gather(get_user_client(), _get_target_channels())
            if _uc is not None and _tgts:
                use_fast_session = True
        except Exception:
            use_fast_session = False

    if not silent_status:
        try:
            if file_size >= TWO_GB_LIMIT_BYTES:
                up_lbl = "UPLOADING >2GB (CBGRAM MAX SPEED)"
            elif use_fast_session:
                up_lbl = "UPLOADING >20MB (SESSION CBGRAM MAX)"
            else:
                up_lbl = "UPLOADING TO DM"
            update_task(stage="Uploading", filename=filename, percent=0.0, processed="0 B", total=humanbytes(file_size), speed="Starting...", eta="Calculating...")
            await msg.edit_text(
                _render_standalone_bar(up_lbl, 0.0, "0 B", humanbytes(file_size), "Starting...", "0s", "Calculating...")
            )
        except Exception:
            pass

    if use_fast_session:
        try:
            link = await _upload_large_via_user_session(
                message=message,
                msg=msg,
                new_file=new_file,
                caption=caption,
                c_time=c_time,
                thumb=thumb,
                duration=duration,
                width=width,
                height=height,
                parse_mode=parse_mode,
                as_doc=as_doc,
                progress_callback=progress_callback,
            )
        except Exception as us_err:
            if file_size >= TWO_GB_LIMIT_BYTES:
                raise
            LOGGER.warning(f"User Session fast upload fallback to Bot (<2GB): {us_err}")
            if as_doc:
                link = await upload_doc(message, msg, c_time, caption, new_file, thumb=thumb, parse_mode=parse_mode, progress_callback=progress_callback)
            else:
                link = await upload_video(
                    message, msg, new_file, caption, c_time, thumb, duration, width, height, parse_mode=parse_mode, progress_callback=progress_callback
                )
    elif as_doc:
        link = await upload_doc(message, msg, c_time, caption, new_file, thumb=thumb, parse_mode=parse_mode, progress_callback=progress_callback)
    else:
        link = await upload_video(
            message, msg, new_file, caption, c_time, thumb, duration, width, height, parse_mode=parse_mode, progress_callback=progress_callback
        )

    if thumb and (not thumb_is_cached) and os.path.isfile(thumb):
        try:
            os.remove(thumb)
        except OSError:
            pass

    return link


def _resolve_dm_target(message):
    """Return (dm_chat_id, is_group_origin) so every upload is delivered to the user's DM, never the Auth Group."""
    if getattr(message, "from_user", None) and getattr(message.from_user, "id", None):
        uid = int(message.from_user.id)
        origin_cid = int(message.chat.id) if getattr(message, "chat", None) else uid
        return uid, (origin_cid != uid)
    cid = int(message.chat.id)
    return cid, False


def _is_dm_unreachable_error(exc: Exception) -> bool:
    if isinstance(exc, (PeerIdInvalid, UserIsBlocked, InputUserDeactivated)):
        return True
    msg_up = str(exc).upper()
    return any(
        tok in msg_up
        for tok in ("PEER_ID_INVALID", "USER_IS_BLOCKED", "INPUT_USER_DEACTIVATED", "BOT_INITIATED", "CHAT_WRITE_FORBIDDEN")
    )


async def _notify_dm_unreachable(message, filename: str, channel_link: str = None):
    mention = message.from_user.mention if getattr(message, "from_user", None) else "User"
    link_line = (
        f"│ ▸ {sc('Saved in Channel')}: <a href='{channel_link}'>{sc('Open File')}</a>\n"
        if channel_link and str(channel_link).startswith("http")
        else ""
    )
    try:
        await message.reply_text(
            f"╭── {bsc('⚠️ COULD NOT DELIVER TO YOUR DM')}\n"
            f"│ ▸ {sc('User')}: {mention}\n"
            f"│ ▸ {sc('File')}: <code>{html.escape(filename[:65])}</code>\n"
            f"{link_line}"
            f"│ ▸ {sc('Please open the bot in Private Chat and press')} <code>/start</code> {sc('so uploads reach your DM.')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
            disable_web_page_preview=True,
        )
    except Exception:
        pass


async def upload_video(
    message, msg, new_file, caption, c_time, thumb, duration, width, height, parse_mode=enums.ParseMode.DISABLED, progress_callback=None
):
    dm_chat_id, is_group_origin = _resolve_dm_target(message)
    targets = await _get_target_channels()
    reply_kw = {"reply_to_message_id": message.id} if not is_group_origin else {}
    prog_fn = progress_callback or progress_for_pyrogram
    prog_args = () if progress_callback else ("📤 Uploading Video to DM...", msg, c_time)

    async def _do_send_video(target_chat, cap_text, pmode, rkw):
        return await app.send_video(
            chat_id=target_chat,
            video=new_file,
            supports_streaming=True,
            parse_mode=pmode,
            caption=cap_text,
            thumb=thumb,
            duration=duration,
            width=width,
            height=height,
            progress=prog_fn,
            progress_args=prog_args,
            **rkw,
        )

    resp = None
    dm_delivered = False
    try:
        resp = await _do_send_video(dm_chat_id, caption, parse_mode, reply_kw)
        dm_delivered = True
    except BadRequest as e:
        if "ENTITY" in str(e).upper() or "PARSE" in str(e).upper():
            plain_cap = re.sub(r"<[^>]+>", "", caption)[:1024]
            parse_mode = enums.ParseMode.DISABLED
            caption = plain_cap
            resp = await _do_send_video(dm_chat_id, caption, parse_mode, reply_kw)
            dm_delivered = True
        elif _is_dm_unreachable_error(e):
            dm_delivered = False
        else:
            raise
    except (PeerIdInvalid, UserIsBlocked, InputUserDeactivated):
        dm_delivered = False

    if not dm_delivered:
        if targets:
            primary_ch = targets[0]
            try:
                resp = await _do_send_video(primary_ch, caption, parse_mode, {})
            except BadRequest as e:
                if "ENTITY" in str(e).upper() or "PARSE" in str(e).upper():
                    caption = re.sub(r"<[^>]+>", "", caption)[:1024]
                    parse_mode = enums.ParseMode.DISABLED
                    resp = await _do_send_video(primary_ch, caption, parse_mode, {})
                else:
                    raise
            if resp and resp.video:
                for extra_ch in targets[1:]:
                    try:
                        await app.send_video(
                            extra_ch,
                            resp.video.file_id,
                            thumb=thumb,
                            caption=caption,
                            duration=duration,
                            width=width,
                            height=height,
                            parse_mode=parse_mode,
                        )
                    except Exception as ex:
                        LOGGER.warning(f"Could not post uploaded video to channel {extra_ch}: {ex}")
            await _notify_dm_unreachable(message, os.path.basename(new_file), resp.link if resp else None)
            return resp.link if resp else None
        await _notify_dm_unreachable(message, os.path.basename(new_file), None)
        raise RuntimeError(
            "Cannot send file to your DM (start the bot in private chat with /start first) and no Log/Dump channel is configured."
        )

    if resp and resp.video:
        for chat_id in targets:
            if chat_id == dm_chat_id:
                continue
            try:
                await app.send_video(
                    chat_id,
                    resp.video.file_id,
                    thumb=thumb,
                    caption=caption,
                    duration=duration,
                    width=width,
                    height=height,
                    parse_mode=parse_mode,
                )
            except Exception as e:
                LOGGER.warning(f"Could not post uploaded video to channel {chat_id}: {e}")

    return resp.link if resp else None


async def upload_doc(message, msg, c_time, caption, new_file, thumb=None, parse_mode=enums.ParseMode.DISABLED, progress_callback=None):
    dm_chat_id, is_group_origin = _resolve_dm_target(message)
    targets = await _get_target_channels()
    reply_kw = {"reply_to_message_id": message.id} if not is_group_origin else {}
    prog_fn = progress_callback or progress_for_pyrogram
    prog_args = () if progress_callback else ("📤 Uploading Document to DM...", msg, c_time)

    async def _do_send_doc(target_chat, cap_text, pmode, rkw):
        return await app.send_document(
            chat_id=target_chat,
            document=new_file,
            thumb=thumb,
            caption=cap_text,
            parse_mode=pmode,
            progress=prog_fn,
            progress_args=prog_args,
            **rkw,
        )

    resp = None
    dm_delivered = False
    try:
        resp = await _do_send_doc(dm_chat_id, caption, parse_mode, reply_kw)
        dm_delivered = True
    except BadRequest as e:
        if "ENTITY" in str(e).upper() or "PARSE" in str(e).upper():
            plain_cap = re.sub(r"<[^>]+>", "", caption)[:1024]
            parse_mode = enums.ParseMode.DISABLED
            caption = plain_cap
            resp = await _do_send_doc(dm_chat_id, caption, parse_mode, reply_kw)
            dm_delivered = True
        elif _is_dm_unreachable_error(e):
            dm_delivered = False
        else:
            raise
    except (PeerIdInvalid, UserIsBlocked, InputUserDeactivated):
        dm_delivered = False

    if not dm_delivered:
        if targets:
            primary_ch = targets[0]
            try:
                resp = await _do_send_doc(primary_ch, caption, parse_mode, {})
            except BadRequest as e:
                if "ENTITY" in str(e).upper() or "PARSE" in str(e).upper():
                    caption = re.sub(r"<[^>]+>", "", caption)[:1024]
                    parse_mode = enums.ParseMode.DISABLED
                    resp = await _do_send_doc(primary_ch, caption, parse_mode, {})
                else:
                    raise
            if resp and resp.document:
                for extra_ch in targets[1:]:
                    try:
                        await app.send_document(
                            extra_ch,
                            resp.document.file_id,
                            thumb=thumb,
                            caption=caption,
                            parse_mode=parse_mode,
                        )
                    except Exception as ex:
                        LOGGER.warning(f"Could not post uploaded document to channel {extra_ch}: {ex}")
            await _notify_dm_unreachable(message, os.path.basename(new_file), resp.link if resp else None)
            return resp.link if resp else None
        await _notify_dm_unreachable(message, os.path.basename(new_file), None)
        raise RuntimeError(
            "Cannot send file to your DM (start the bot in private chat with /start first) and no Log/Dump channel is configured."
        )

    if resp and resp.document:
        for chat_id in targets:
            if chat_id == dm_chat_id:
                continue
            try:
                await app.send_document(
                    chat_id,
                    resp.document.file_id,
                    thumb=thumb,
                    caption=caption,
                    parse_mode=parse_mode,
                )
            except Exception as e:
                LOGGER.warning(f"Could not post uploaded document to channel {chat_id}: {e}")

    return resp.link if resp else None


async def _upload_large_via_user_session(
    message,
    msg,
    new_file,
    caption,
    c_time,
    thumb,
    duration,
    width,
    height,
    parse_mode=enums.ParseMode.DISABLED,
    as_doc=False,
    progress_callback=None,
):
    """
    Max-speed cbgram User Session upload pipeline for files > 2GB (up to 4GB):
    1. Upload directly to Log Channel (or first Dump Channel) using cbgram User Session.
    2. Copy the uploaded message from that channel directly to the user's DM (never the Auth Group) via Bot.
    3. Copy to any additional Dump Channels if configured.
    """
    targets = await _get_target_channels()
    if not targets:
        err_text = (
            f"╭── {bsc('❌ LOG / DUMP CHANNEL NOT CONFIGURED')}\n"
            f"│ {sc('Cannot use 4GB User Session until a Log Channel or Dump Channel is configured!')}\n"
            f"│ ▸ {sc('Open')} <code>/panel</code> → <b>{sc('Channels & Log')}</b> {sc('to add one first.')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        try:
            await msg.edit_text(err_text)
        except Exception:
            pass
        raise RuntimeError(
            "Log Channel or Dump Channel is not configured! Cannot use User Session until configured in /panel → Channels & Log."
        )

    user_client = await get_user_client()
    if user_client is None:
        err_text = (
            f"╭── {bsc('❌ USER SESSION (4GB) NOT CONFIGURED')}\n"
            f"│ {sc('File is larger than 2GB! Set a Telegram Premium User Session String in')} <code>/panel</code> → <b>{sc('User Session (4GB)')}</b>.\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        try:
            await msg.edit_text(err_text)
        except Exception:
            pass
        raise RuntimeError(
            "File is larger than 2GB! Please set a Telegram Premium User Session String in /panel → User Session (4GB)."
        )

    primary_channel = targets[0]
    label = "🚀 Uploading Doc (cbgram Max Speed)..." if as_doc else "🚀 Uploading Video (cbgram Max Speed)..."
    prog_fn = progress_callback or progress_for_pyrogram
    prog_args = () if progress_callback else (label, msg, c_time)

    async def _send_to_channel(cap_text, pmode):
        if as_doc:
            return await user_client.send_document(
                chat_id=primary_channel,
                document=new_file,
                thumb=thumb,
                caption=cap_text,
                parse_mode=pmode,
                progress=prog_fn,
                progress_args=prog_args,
            )
        return await user_client.send_video(
            chat_id=primary_channel,
            video=new_file,
            supports_streaming=True,
            parse_mode=pmode,
            caption=cap_text,
            thumb=thumb,
            duration=duration,
            width=width,
            height=height,
            progress=prog_fn,
            progress_args=prog_args,
        )

    try:
        uploaded = await _send_to_channel(caption, parse_mode)
    except BadRequest as e:
        if "ENTITY" in str(e).upper() or "PARSE" in str(e).upper():
            plain_cap = re.sub(r"<[^>]+>", "", caption)[:1024]
            uploaded = await _send_to_channel(plain_cap, enums.ParseMode.DISABLED)
        else:
            raise

    if not uploaded:
        raise RuntimeError("User Session upload returned empty response.")

    # Step 2: Always copy from Log/Dump channel straight into the user's private DM (never into Auth Group)
    dm_chat_id, is_group_origin = _resolve_dm_target(message)
    user_copy = None
    if dm_chat_id != primary_channel:
        try:
            copy_kw = {"reply_to_message_id": message.id} if not is_group_origin else {}
            user_copy = await app.copy_message(
                chat_id=dm_chat_id,
                from_chat_id=primary_channel,
                message_id=uploaded.id,
                **copy_kw,
            )
        except Exception as e:
            if _is_dm_unreachable_error(e):
                LOGGER.warning(f"User DM {dm_chat_id} unreachable for >2GB copy: {e}")
                await _notify_dm_unreachable(message, os.path.basename(new_file), uploaded.link)
            else:
                LOGGER.warning(f"Bot copy_message to user DM {dm_chat_id} failed, retrying plain: {e}")
                try:
                    user_copy = await app.copy_message(
                        chat_id=dm_chat_id,
                        from_chat_id=primary_channel,
                        message_id=uploaded.id,
                    )
                except Exception as e2:
                    LOGGER.warning(f"Retry copy_message to user DM {dm_chat_id} failed: {e2}")
                    await _notify_dm_unreachable(message, os.path.basename(new_file), uploaded.link)

    # Step 3: Copy to any remaining dump channels
    for extra_ch in targets[1:]:
        if extra_ch in (primary_channel, dm_chat_id):
            continue
        try:
            await app.copy_message(
                chat_id=extra_ch,
                from_chat_id=primary_channel,
                message_id=uploaded.id,
            )
        except Exception as e:
            LOGGER.warning(f"Could not copy >2GB upload to extra channel {extra_ch}: {e}")

    return (user_copy.link if user_copy else None) or uploaded.link


async def upload_via_user_session(
    message,
    msg,
    new_file,
    caption,
    c_time,
    thumb=None,
    duration=0,
    width=0,
    height=0,
    parse_mode=enums.ParseMode.DISABLED,
    as_doc=False,
    progress_callback=None,
):
    """Public wrapper around _upload_large_via_user_session for media tools and large files."""
    return await _upload_large_via_user_session(
        message=message,
        msg=msg,
        new_file=new_file,
        caption=caption,
        c_time=c_time,
        thumb=thumb,
        duration=duration,
        width=width,
        height=height,
        parse_mode=parse_mode,
        as_doc=as_doc,
        progress_callback=progress_callback,
    )
