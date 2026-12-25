import html
import os
import re
import time

from pyrogram import enums
from pyrogram.errors import BadRequest

from ... import BOT_HANDLE, BOT_NAME, LOGGER, app, download_dir, log
from ..database.access_db import db
from ..display_progress import TimeFormatter, humanbytes, progress_for_pyrogram
from ..encoding import get_codec, get_duration, get_thumbnail, get_width_height
from ..languages import extract_audio_languages

_BOLD_TAG_RE = re.compile(r"</?(?:b|strong)\s*>", re.IGNORECASE)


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
        v_codecs = get_codec(new_file, channel="v:0")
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
        langs_en, langs_native = extract_audio_languages(new_file)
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


async def upload_to_tg(new_file, message, msg):
    c_time = time.time()
    filename = os.path.basename(new_file)
    duration = get_duration(new_file) or 0
    user_id = message.from_user.id

    custom_thumb = await db.get_thumbnail(user_id)
    thumb = None
    if custom_thumb:
        try:
            thumb = await app.download_media(
                custom_thumb,
                file_name=os.path.join(download_dir, f"{time.time()}.jpg"),
            )
        except Exception as e:
            LOGGER.warning(f"Custom thumbnail download failed, falling back to auto-thumb: {e}")
            thumb = None

    if not thumb:
        thumb = get_thumbnail(new_file, download_dir, duration / 4 if duration > 0 else 0)

    width, height = get_width_height(new_file)
    caption, parse_mode = await _build_upload_caption(user_id, new_file, filename, duration, width, height)

    if await db.get_upload_as_doc(user_id) is True:
        link = await upload_doc(message, msg, c_time, caption, new_file, thumb=thumb, parse_mode=parse_mode)
    else:
        link = await upload_video(
            message, msg, new_file, caption, c_time, thumb, duration, width, height, parse_mode=parse_mode
        )

    if thumb and os.path.isfile(thumb):
        try:
            os.remove(thumb)
        except OSError:
            pass

    return link


async def upload_video(
    message, msg, new_file, caption, c_time, thumb, duration, width, height, parse_mode=enums.ParseMode.DISABLED
):
    try:
        resp = await message.reply_video(
            new_file,
            supports_streaming=True,
            parse_mode=parse_mode,
            caption=caption,
            thumb=thumb,
            duration=duration,
            width=width,
            height=height,
            progress=progress_for_pyrogram,
            progress_args=("📤 Uploading Video...", msg, c_time),
        )
    except BadRequest as e:
        if "ENTITY" in str(e).upper() or "PARSE" in str(e).upper():
            # Fallback to plain text if user wrote malformed HTML tags in custom caption
            plain_cap = re.sub(r"<[^>]+>", "", caption)[:1024]
            parse_mode = enums.ParseMode.DISABLED
            caption = plain_cap
            resp = await message.reply_video(
                new_file,
                supports_streaming=True,
                parse_mode=parse_mode,
                caption=caption,
                thumb=thumb,
                duration=duration,
                width=width,
                height=height,
                progress=progress_for_pyrogram,
                progress_args=("📤 Uploading Video...", msg, c_time),
            )
        else:
            raise

    if resp and resp.video:
        for chat_id in await _get_target_channels():
            if chat_id == message.chat.id:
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


async def upload_doc(message, msg, c_time, caption, new_file, thumb=None, parse_mode=enums.ParseMode.DISABLED):
    try:
        resp = await message.reply_document(
            new_file,
            thumb=thumb,
            caption=caption,
            parse_mode=parse_mode,
            progress=progress_for_pyrogram,
            progress_args=("📤 Uploading Document...", msg, c_time),
        )
    except BadRequest as e:
        if "ENTITY" in str(e).upper() or "PARSE" in str(e).upper():
            plain_cap = re.sub(r"<[^>]+>", "", caption)[:1024]
            parse_mode = enums.ParseMode.DISABLED
            caption = plain_cap
            resp = await message.reply_document(
                new_file,
                thumb=thumb,
                caption=caption,
                parse_mode=parse_mode,
                progress=progress_for_pyrogram,
                progress_args=("📤 Uploading Document...", msg, c_time),
            )
        else:
            raise

    if resp and resp.document:
        for chat_id in await _get_target_channels():
            if chat_id == message.chat.id:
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
