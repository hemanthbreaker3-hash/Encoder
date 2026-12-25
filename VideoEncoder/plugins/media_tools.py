import asyncio
import html
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import time

from pyrogram import Client, filters
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

from .. import BOT_HANDLE, BOT_NAME, LOGGER, app, download_dir, encode_dir, memory_file
from ..utils.cmd_parser import format_quality_label, parse_command_flags
from ..utils.database.access_db import db
from ..utils.database.add_user import AddUserToDatabase
from ..utils.display_progress import (
    TimeFormatter,
    _render_standalone_bar,
    humanbytes,
    progress_for_pyrogram,
)
from ..utils.encoding import encode as run_encode, get_duration, get_last_encode_error
from ..utils.helper import check_chat, handle_url
from ..utils.languages import _lookup_lang
from ..utils.ui_style import bsc, btn, sc
from ..utils.uploads.telegram import _get_target_channels, upload_to_tg
from ..utils.user_session import get_user_client

# Short-lived session cache for interactive /extract and /mediainfo .txt export
_MTOOL_SESSIONS = {}
_MTOOL_TTL = 600  # 10 minutes
# Active interactive merge / addsub / addaudio sessions keyed by (chat_id, user_id)
_MERGE_SESSIONS = {}
_MUX_SESSIONS = {}

_CODEC_EXT_MAP = {
    "aac": "m4a",
    "mp3": "mp3",
    "opus": "opus",
    "vorbis": "ogg",
    "flac": "flac",
    "ac3": "ac3",
    "eac3": "eac3",
    "dts": "dts",
    "truehd": "thd",
    "pcm_s16le": "wav",
    "pcm_s24le": "wav",
    "subrip": "srt",
    "srt": "srt",
    "ass": "ass",
    "ssa": "ass",
    "webvtt": "vtt",
    "mov_text": "srt",
    "hdmv_pgs_subtitle": "sup",
    "dvd_subtitle": "sub",
}


def _cleanup_expired_sessions():
    now = time.time()
    expired = [k for k, v in _MTOOL_SESSIONS.items() if now > v.get("expires", 0)]
    for k in expired:
        sess = _MTOOL_SESSIONS.pop(k, None)
        if sess:
            _cleanup_dir(sess.get("workdir"))



async def _finish_upload_status(status: Message, origin_msg: Message, label: str = "File"):
    """Delete status in private DM; in Auth Group, show a compact Delivered-to-DM confirmation."""
    is_group = bool(
        getattr(origin_msg, "from_user", None)
        and getattr(origin_msg, "chat", None)
        and origin_msg.chat.id != origin_msg.from_user.id
    )
    if is_group:
        mention = origin_msg.from_user.mention if origin_msg.from_user else "User"
        try:
            await status.edit_text(
                f"╭── {bsc(f'✅ {BOT_NAME} • DELIVERED TO DM')}\n"
                f"│ ▸ {sc('User')}: {mention}\n"
                f"│ ▸ {sc('Item')}: <code>{html.escape(str(label)[:65])}</code>\n"
                f"│ ▸ {sc('Check your Private Chat with the bot.')}\n"
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
                disable_web_page_preview=True,
            )
            return
        except Exception:
            pass
    try:
        await status.delete()
    except Exception:
        pass


def _cleanup_dir(path: str):
    if path and os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
    elif path and os.path.isfile(path):
        try:
            os.remove(path)
        except OSError:
            pass


def _parse_timestamp(raw: str) -> float:
    """Parse HH:MM:SS(.ms), MM:SS(.ms), or raw seconds into float seconds."""
    s = (raw or "").strip()
    if not s:
        raise ValueError("Empty timestamp")
    if ":" in s:
        parts = s.split(":")
        if len(parts) == 2:
            m, sec = float(parts[0]), float(parts[1])
            if m < 0 or sec < 0:
                raise ValueError("Negative timestamp")
            return m * 60.0 + sec
        if len(parts) == 3:
            h, m, sec = float(parts[0]), float(parts[1]), float(parts[2])
            if h < 0 or m < 0 or sec < 0:
                raise ValueError("Negative timestamp")
            return h * 3600.0 + m * 60.0 + sec
        raise ValueError(f"Invalid timestamp: {raw}")
    val = float(s)
    if val < 0:
        raise ValueError("Negative timestamp")
    return val


def _fmt_ts(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _sanitize_filename(name: str, fallback: str = "output.mkv") -> str:
    clean = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (name or "").strip()).strip(". ")
    return clean or fallback


async def _run_cmd(cmd: list, timeout: int = 1800) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except Exception:
            pass
        return -1, "", "Command timed out"
    return (
        proc.returncode,
        (out or b"").decode("utf-8", errors="replace"),
        (err or b"").decode("utf-8", errors="replace"),
    )


async def _probe_media(target: str) -> dict:
    cmd = [
        "ffprobe",
        "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        target,
    ]
    rc, out, err = await _run_cmd(cmd, timeout=90)
    if rc != 0 or not out.strip():
        raise RuntimeError(err.strip() or "ffprobe failed to inspect media.")
    return json.loads(out)


def _get_media_msg(message: Message):
    reply = message.reply_to_message
    if reply and (reply.video or reply.document or reply.audio or reply.animation):
        return reply
    if message.video or message.document or message.audio or message.animation:
        return message
    return None


def _media_display_name(media_msg: Message) -> str:
    for attr in ("video", "document", "audio", "animation"):
        obj = getattr(media_msg, attr, None)
        if obj and getattr(obj, "file_name", None):
            return obj.file_name
    return f"media_{media_msg.id}.mkv"


async def _download_replied_media(client: Client, media_msg: Message, status_msg: Message, workdir: str) -> str:
    os.makedirs(workdir, exist_ok=True)
    fname = _sanitize_filename(_media_display_name(media_msg), f"media_{media_msg.id}.mkv")
    dest = os.path.join(workdir, fname)
    c_time = time.time()
    path = await client.download_media(
        media_msg,
        file_name=dest,
        progress=progress_for_pyrogram,
        progress_args=(f"📥 Downloading {fname}", status_msg, c_time),
    )
    if not path or not os.path.isfile(path):
        raise RuntimeError("Failed to download media from Telegram.")
    return path


def _format_mediainfo_card(probe: dict, display_name: str) -> tuple[str, str]:
    """Return (short HTML card, full plain-text report)."""
    fmt = probe.get("format") or {}
    streams = probe.get("streams") or []

    size_bytes = int(fmt.get("size") or 0)
    dur_sec = float(fmt.get("duration") or 0)
    bitrate = int(fmt.get("bit_rate") or 0)
    fmt_name = (fmt.get("format_long_name") or fmt.get("format_name") or "Unknown").split(",")[0]

    v_streams = [s for s in streams if s.get("codec_type") == "video"]
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]
    s_streams = [s for s in streams if s.get("codec_type") == "subtitle"]

    lines = [
        f"╭── {bsc(f'✦ {BOT_NAME} • MEDIAINFO ✦')}",
        f"│ ▸ {sc('File')}: <code>{html.escape(display_name[:80])}</code>",
        f"│ ▸ {sc('Format')}: <code>{html.escape(fmt_name)}</code>  •  {sc('Size')}: <code>{humanbytes(size_bytes) if size_bytes else 'N/A'}</code>",
        f"│ ▸ {sc('Duration')}: <code>{_fmt_ts(dur_sec)}</code>  •  {sc('Bitrate')}: <code>{bitrate // 1000} kbps</code>" if bitrate else f"│ ▸ {sc('Duration')}: <code>{_fmt_ts(dur_sec)}</code>",
    ]

    if v_streams:
        v = v_streams[0]
        vcodec = (v.get("codec_name") or "unknown").upper()
        profile = v.get("profile") or ""
        w, h = v.get("width") or 0, v.get("height") or 0
        pix = v.get("pix_fmt") or ""
        bit_depth = "10-bit" if "10" in pix else ("12-bit" in pix and "12-bit" or "8-bit")
        fps_raw = v.get("r_frame_rate") or v.get("avg_frame_rate") or ""
        fps_str = ""
        if "/" in fps_raw:
            try:
                num, den = fps_raw.split("/", 1)
                if float(den) > 0:
                    fps_str = f" • {float(num) / float(den):.2f} fps"
            except Exception:
                pass
        v_detail = f"{vcodec}{f' ({profile})' if profile else ''} • {w}x{h} • {bit_depth}{fps_str}"
        lines.append(f"│\n│ {bsc('🎬 VIDEO')} ({len(v_streams)})")
        lines.append(f"│ ▸ <code>{html.escape(v_detail)}</code>")

    if a_streams:
        lines.append(f"│\n│ {bsc('🎵 AUDIO TRACKS')} ({len(a_streams)})")
        for idx, a in enumerate(a_streams[:8], 1):
            tags = a.get("tags") or {}
            lang_raw = tags.get("language") or tags.get("LANGUAGE") or "und"
            en, nat = _lookup_lang(lang_raw)
            lang_lbl = f"{en} ({nat})" if nat and nat != en else (en or lang_raw.upper())
            acodec = (a.get("codec_name") or "?").upper()
            ch = a.get("channel_layout") or f"{a.get('channels', '?')}ch"
            abr = int(a.get("bit_rate") or 0)
            abr_s = f" • {abr // 1000}k" if abr else ""
            title = tags.get("title") or ""
            title_s = f" — {title[:24]}" if title else ""
            lines.append(
                f"│ ▸ <code>#{idx}</code> {html.escape(lang_lbl)} • <code>{acodec} {ch}{abr_s}</code>{html.escape(title_s)}"
            )
        if len(a_streams) > 8:
            lines.append(f"│ ▸ <i>+{len(a_streams) - 8} more audio tracks</i>")

    if s_streams:
        lines.append(f"│\n│ {bsc('💬 SUBTITLES')} ({len(s_streams)})")
        for idx, sub in enumerate(s_streams[:8], 1):
            tags = sub.get("tags") or {}
            lang_raw = tags.get("language") or tags.get("LANGUAGE") or "und"
            en, _ = _lookup_lang(lang_raw)
            lang_lbl = en or lang_raw.upper()
            scodec = (sub.get("codec_name") or "?").upper()
            title = tags.get("title") or ""
            title_s = f" — {title[:24]}" if title else ""
            lines.append(
                f"│ ▸ <code>#{idx}</code> {html.escape(lang_lbl)} • <code>{scodec}</code>{html.escape(title_s)}"
            )
        if len(s_streams) > 8:
            lines.append(f"│ ▸ <i>+{len(s_streams) - 8} more subtitle tracks</i>")

    lines.append(f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>")
    card_html = "\n".join(lines)

    # Full plain-text technical dump
    txt_lines = [
        f"=== {BOT_NAME} ({BOT_HANDLE}) — FULL MEDIAINFO REPORT ===",
        f"File: {display_name}",
        f"Container: {fmt_name}",
        f"Size: {humanbytes(size_bytes)} ({size_bytes} bytes)" if size_bytes else "Size: N/A",
        f"Duration: {_fmt_ts(dur_sec)} ({dur_sec:.2f}s)",
        f"Overall Bitrate: {bitrate // 1000} kbps" if bitrate else "Overall Bitrate: N/A",
        "",
    ]
    for s in streams:
        stype = (s.get("codec_type") or "unknown").upper()
        txt_lines.append(f"--- Stream #{s.get('index')} [{stype}] ---")
        for key in ("codec_name", "codec_long_name", "profile", "width", "height", "pix_fmt", "r_frame_rate", "channels", "channel_layout", "sample_rate", "bit_rate"):
            if s.get(key) is not None:
                txt_lines.append(f"  {key}: {s.get(key)}")
        tags = s.get("tags") or {}
        for tk, tv in tags.items():
            txt_lines.append(f"  tag.{tk}: {tv}")
        txt_lines.append("")

    return card_html, "\n".join(txt_lines)


# =====================================================================
# 1. /mediainfo (or /mi) — Full Technical MediaInfo Inspector
# =====================================================================
@app.on_message(filters.command(["mediainfo", "mi"]))
async def mediainfo_command(client: Client, message: Message):
    if not await check_chat(message, chat="Both"):
        return
    await AddUserToDatabase(client, message)
    _cleanup_expired_sessions()

    parts = (message.text or "").split(maxsplit=1)
    url_arg = parts[1].strip() if len(parts) > 1 and parts[1].strip().startswith(("http://", "https://")) else None
    media_msg = _get_media_msg(message)

    if not url_arg and not media_msg:
        await message.reply_text(
            f"╭── {bsc('🔎 MEDIAINFO INSPECTOR')}\n"
            f"│ {sc('Reply to any video, audio, or document with')} <code>/mediainfo</code>\n"
            f"│ {sc('Or pass a direct URL')}: <code>/mediainfo https://...</code>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    status = await message.reply_text(f"🔎 {bsc('INSPECTING MEDIA STREAMS...')}")
    workdir = os.path.join(download_dir, f"mi_{message.from_user.id}_{int(time.time())}")
    try:
        if url_arg:
            target = url_arg
            display_name = url_arg.split("/")[-1].split("?")[0] or "Direct URL"
        else:
            target = await _download_replied_media(client, media_msg, status, workdir)
            display_name = os.path.basename(target)

        probe = await _probe_media(target)
        card_html, full_txt = _format_mediainfo_card(probe, display_name)

        token = secrets.token_hex(6)
        _MTOOL_SESSIONS[token] = {
            "type": "mediainfo",
            "uid": message.from_user.id,
            "name": _sanitize_filename(os.path.splitext(display_name)[0], "mediainfo") + "_mediainfo.txt",
            "txt": full_txt,
            "expires": time.time() + _MTOOL_TTL,
        }
        kb = InlineKeyboardMarkup([
            [
                btn("📄 Full Report (.txt)", callback_data=f"mtool:mitxt:{token}", style="primary"),
                btn("✖️ Close", callback_data=f"mtool:close:{token}", style="danger"),
            ]
        ])
        await status.edit_text(card_html, reply_markup=kb, disable_web_page_preview=True)
    except Exception as e:
        LOGGER.error(f"MediaInfo error: {e}")
        await status.edit_text(f"❌ {bsc('MEDIAINFO FAILED')}: <code>{html.escape(str(e)[:400])}</code>")
    finally:
        _cleanup_dir(workdir)


# =====================================================================
# 2. /trim (or /cut) — Instant Lossless Video Trimmer
# =====================================================================
@app.on_message(filters.command(["trim", "cut"]))
async def trim_command(client: Client, message: Message):
    if not await check_chat(message, chat="Both"):
        return
    await AddUserToDatabase(client, message)

    media_msg = _get_media_msg(message)
    raw_args = (message.text or "").split(maxsplit=1)
    arg_str = raw_args[1].strip() if len(raw_args) > 1 else ""

    if not media_msg or not arg_str:
        await message.reply_text(
            f"╭── {bsc('✂️ LOSSLESS VIDEO TRIMMER')}\n"
            f"│ {sc('Reply to any video with start & end timestamps:')}\n"
            f"│ ▸ <code>/trim 00:01:20 00:03:45</code>\n"
            f"│ ▸ <code>/trim 1:20-3:45 -n Clip.mkv</code>\n"
            f"│ ▸ {sc('Zero re-encoding • Preserves all audio & subtitle tracks')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    # Optional -n CustomName
    custom_name = None
    name_match = re.search(r"\s-n\s+(.+)$", arg_str)
    if name_match:
        custom_name = name_match.group(1).strip().strip('"').strip("'")
        arg_str = arg_str[:name_match.start()].strip()

    if "-" in arg_str and " " not in arg_str:
        t_parts = arg_str.split("-", 1)
    else:
        t_parts = arg_str.split()

    if len(t_parts) < 2:
        await message.reply_text(f"❌ {bsc('PROVIDE BOTH START AND END TIME')}: <code>/trim 00:01:00 00:02:30</code>")
        return

    try:
        start_s = _parse_timestamp(t_parts[0])
        end_s = _parse_timestamp(t_parts[1])
        if end_s <= start_s:
            raise ValueError("End time must be greater than start time.")
    except Exception as e:
        await message.reply_text(f"❌ {bsc('INVALID TIMESTAMP')}: <code>{html.escape(str(e))}</code>")
        return

    status = await message.reply_text(f"✂️ {bsc(f'PREPARING LOSSLESS TRIM ({_fmt_ts(start_s)} → {_fmt_ts(end_s)})...')}")
    workdir = os.path.join(download_dir, f"trim_{message.from_user.id}_{int(time.time())}")
    out_dir = os.path.join(encode_dir, f"trim_{message.from_user.id}_{int(time.time())}")
    try:
        os.makedirs(out_dir, exist_ok=True)
        in_path = await _download_replied_media(client, media_msg, status, workdir)
        base, ext = os.path.splitext(os.path.basename(in_path))
        ext = ext or ".mkv"
        out_name = _sanitize_filename(custom_name, f"{base}_trim{ext}") if custom_name else f"{base}_trim{ext}"
        if not os.path.splitext(out_name)[1]:
            out_name += ext
        out_path = os.path.join(out_dir, out_name)

        await status.edit_text(f"✂️ {bsc(f'TRIMMING {_fmt_ts(start_s)} → {_fmt_ts(end_s)} (LOSSLESS)...')}")
        cmd = [
            "ffmpeg", "-hide_banner", "-y",
            "-ss", f"{start_s:.3f}",
            "-to", f"{end_s:.3f}",
            "-i", in_path,
            "-map", "0",
            "-c", "copy",
            "-avoid_negative_ts", "make_zero",
            out_path,
        ]
        rc, _, err = await _run_cmd(cmd, timeout=900)
        if rc != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
            raise RuntimeError(err[-400:] if err else "FFmpeg trim failed.")

        await upload_to_tg(out_path, message, status)
        await _finish_upload_status(status, message, os.path.basename(out_path))
    except Exception as e:
        LOGGER.error(f"Trim error: {e}")
        await status.edit_text(f"❌ {bsc('TRIM FAILED')}: <code>{html.escape(str(e)[:400])}</code>")
    finally:
        _cleanup_dir(workdir)
        _cleanup_dir(out_dir)


# =====================================================================
# 3. /sample — Instant Preview Clip Generator
# =====================================================================
@app.on_message(filters.command("sample"))
async def sample_command(client: Client, message: Message):
    if not await check_chat(message, chat="Both"):
        return
    await AddUserToDatabase(client, message)

    media_msg = _get_media_msg(message)
    if not media_msg:
        await message.reply_text(
            f"╭── {bsc('🎞 VIDEO SAMPLE GENERATOR')}\n"
            f"│ {sc('Reply to any video with:')}\n"
            f"│ ▸ <code>/sample</code> — {sc('30s preview clip (auto-skips intro)')}\n"
            f"│ ▸ <code>/sample 45</code> — {sc('Custom duration (5–180s)')}\n"
            f"│ ▸ <code>/sample 30 00:05:00</code> — {sc('Custom duration + start time')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    parts = (message.text or "").split()
    sample_sec = 30
    custom_start = None
    if len(parts) >= 2:
        try:
            sample_sec = max(5, min(180, int(float(parts[1]))))
        except ValueError:
            await message.reply_text(f"❌ {bsc('INVALID DURATION')}: <code>/sample 30</code>")
            return
    if len(parts) >= 3:
        try:
            custom_start = _parse_timestamp(parts[2])
        except ValueError as e:
            await message.reply_text(f"❌ {bsc('INVALID START TIME')}: <code>{html.escape(str(e))}</code>")
            return

    status = await message.reply_text(f"🎞 {bsc(f'GENERATING {sample_sec}S SAMPLE CLIP...')}")
    workdir = os.path.join(download_dir, f"sample_{message.from_user.id}_{int(time.time())}")
    out_dir = os.path.join(encode_dir, f"sample_{message.from_user.id}_{int(time.time())}")
    try:
        os.makedirs(out_dir, exist_ok=True)
        in_path = await _download_replied_media(client, media_msg, status, workdir)
        total_dur = get_duration(in_path) or 0

        if custom_start is not None:
            start_s = custom_start
        elif total_dur > sample_sec * 2:
            start_s = int(total_dur * 0.25)
        else:
            start_s = 0

        base, ext = os.path.splitext(os.path.basename(in_path))
        ext = ext or ".mkv"
        out_path = os.path.join(out_dir, f"{base}_Sample_{sample_sec}s{ext}")

        await status.edit_text(f"🎞 {bsc(f'EXTRACTING {sample_sec}S SAMPLE FROM {_fmt_ts(start_s)}...')}")
        cmd = [
            "ffmpeg", "-hide_banner", "-y",
            "-ss", f"{start_s:.3f}",
            "-t", str(sample_sec),
            "-i", in_path,
            "-map", "0",
            "-c", "copy",
            "-avoid_negative_ts", "make_zero",
            out_path,
        ]
        rc, _, err = await _run_cmd(cmd, timeout=600)
        if rc != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
            raise RuntimeError(
                "Lossless stream-copy sample failed (re-encoding is strictly disabled). "
                + (err[-300:] if err else "")
            )

        await upload_to_tg(out_path, message, status)
        await _finish_upload_status(status, message, os.path.basename(out_path))
    except Exception as e:
        LOGGER.error(f"Sample error: {e}")
        await status.edit_text(f"❌ {bsc('SAMPLE FAILED')}: <code>{html.escape(str(e)[:400])}</code>")
    finally:
        _cleanup_dir(workdir)
        _cleanup_dir(out_dir)


# =====================================================================
# 4. /ss (or /screenshots) — Video Screenshots & 3x3 Contact Sheet Grid
# =====================================================================
@app.on_message(filters.command(["ss", "screenshots"]))
async def screenshots_command(client: Client, message: Message):
    if not await check_chat(message, chat="Both"):
        return
    await AddUserToDatabase(client, message)

    media_msg = _get_media_msg(message)
    if not media_msg:
        await message.reply_text(
            f"╭── {bsc('📸 VIDEO SCREENSHOTS & CONTACT SHEET')}\n"
            f"│ {sc('Reply to any video with:')}\n"
            f"│ ▸ <code>/ss</code> — {sc('6 evenly-spaced HD screenshots (album)')}\n"
            f"│ ▸ <code>/ss 8</code> — {sc('Custom count (2–10 screenshots)')}\n"
            f"│ ▸ <code>/ss grid</code> — {sc('3x3 tiled contact-sheet collage')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    parts = (message.text or "").split()
    grid_mode = False
    count = 6
    if len(parts) >= 2:
        arg = parts[1].strip().lower()
        if arg in ("grid", "sheet", "collage"):
            grid_mode = True
            count = 9
        else:
            try:
                count = max(2, min(10, int(arg)))
            except ValueError:
                await message.reply_text(f"❌ {bsc('INVALID COUNT')}: {sc('Use')} <code>/ss 6</code> {sc('or')} <code>/ss grid</code>")
                return

    status = await message.reply_text(
        f"📸 {bsc('GENERATING 3X3 CONTACT SHEET...' if grid_mode else f'EXTRACTING {count} HD SCREENSHOTS...')}"
    )
    workdir = os.path.join(download_dir, f"ss_{message.from_user.id}_{int(time.time())}")
    try:
        in_path = await _download_replied_media(client, media_msg, status, workdir)
        dur = get_duration(in_path) or 0
        if dur <= 0:
            raise RuntimeError("Could not detect video duration.")

        base = os.path.basename(in_path)
        if grid_mode:
            sheet_path = os.path.join(workdir, "contact_sheet.jpg")
            step = max(1.0, dur / 10.0)
            vf = f"fps=1/{step:.3f},scale=480:-1,tile=3x3:padding=6:margin=6:color=black"
            cmd = [
                "ffmpeg", "-hide_banner", "-y",
                "-i", in_path,
                "-frames:v", "1",
                "-vf", vf,
                "-q:v", "2",
                sheet_path,
            ]
            rc, _, err = await _run_cmd(cmd, timeout=300)
            if rc != 0 or not os.path.isfile(sheet_path):
                raise RuntimeError(err[-400:] if err else "Contact sheet generation failed.")
            await message.reply_photo(
                photo=sheet_path,
                caption=(
                    f"╭── {bsc(f'📸 {BOT_NAME} • 3X3 CONTACT SHEET')}\n"
                    f"│ ▸ {sc('File')}: <code>{html.escape(base[:70])}</code>\n"
                    f"│ ▸ {sc('Duration')}: <code>{_fmt_ts(dur)}</code>\n"
                    f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
                ),
            )
        else:
            step = dur / (count + 1)
            shots = []
            for i in range(1, count + 1):
                ts = step * i
                out_img = os.path.join(workdir, f"shot_{i:02d}.jpg")
                cmd = [
                    "ffmpeg", "-hide_banner", "-y",
                    "-ss", f"{ts:.3f}",
                    "-i", in_path,
                    "-frames:v", "1",
                    "-q:v", "2",
                    out_img,
                ]
                rc, _, _ = await _run_cmd(cmd, timeout=90)
                if rc == 0 and os.path.isfile(out_img) and os.path.getsize(out_img) > 0:
                    shots.append((out_img, _fmt_ts(ts)))

            if not shots:
                raise RuntimeError("No screenshots could be extracted.")

            media_group = []
            for idx, (img_path, ts_lbl) in enumerate(shots):
                cap = (
                    f"📸 {bsc(f'{BOT_NAME} • {len(shots)} SCREENSHOTS')}\n"
                    f"▸ <code>{html.escape(base[:65])}</code> • <code>{_fmt_ts(dur)}</code>"
                    if idx == 0
                    else ""
                )
                media_group.append(InputMediaPhoto(media=img_path, caption=cap))
            dm_cid = message.from_user.id if message.from_user else message.chat.id
            is_grp = bool(message.from_user and message.chat and message.chat.id != dm_cid)
            try:
                await client.send_media_group(
                    chat_id=dm_cid,
                    media=media_group,
                    **({} if is_grp else {"reply_to_message_id": message.id}),
                )
            except Exception:
                await client.send_media_group(
                    chat_id=message.chat.id,
                    media=media_group,
                    reply_to_message_id=message.id,
                )

        await _finish_upload_status(status, message, f"Screenshots ({base[:45]})")
    except Exception as e:
        LOGGER.error(f"Screenshots error: {e}")
        await status.edit_text(f"❌ {bsc('SCREENSHOTS FAILED')}: <code>{html.escape(str(e)[:400])}</code>")
    finally:
        _cleanup_dir(workdir)


# =====================================================================
# 5. /extract — Interactive Lossless Audio & Subtitle Track Extractor
# =====================================================================
_EXTRACT_PAGE_SIZE = 8


def _render_extract_page(token: str, sess: dict, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    ordered = sess.get("ordered_tids") or list(sess["tracks"].keys())
    total_pages = max(1, (len(ordered) + _EXTRACT_PAGE_SIZE - 1) // _EXTRACT_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = ordered[page * _EXTRACT_PAGE_SIZE : (page + 1) * _EXTRACT_PAGE_SIZE]

    rows = []
    for tid in chunk:
        t = sess["tracks"][tid]
        style = "primary" if t["kind"] == "audio" else "success"
        rows.append([btn(t["label"], callback_data=f"mtool:ext:{token}:{tid}", style=style)])

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(btn("⬅️ Prev", callback_data=f"mtool:extpage:{token}:{page - 1}", style="primary"))
        nav.append(btn(f"📄 {page + 1}/{total_pages}", callback_data="mtool:noop:0"))
        if page + 1 < total_pages:
            nav.append(btn("Next ➡️", callback_data=f"mtool:extpage:{token}:{page + 1}", style="primary"))
        rows.append(nav)

    if sess.get("sub_count", 0) > 1:
        rows.append([btn(f"📦 Extract All Subtitles ({sess['sub_count']})", callback_data=f"mtool:extallsub:{token}", style="success")])
    rows.append([btn("✖️ Close & Clean", callback_data=f"mtool:close:{token}", style="danger")])

    page_lbl = f" • {sc('Page')} <code>{page + 1}/{total_pages}</code>" if total_pages > 1 else ""
    text = (
        f"╭── {bsc(f'🎛 {BOT_NAME} • TRACK EXTRACTOR')}\n"
        f"│ ▸ {sc('File')}: <code>{html.escape(os.path.basename(sess['file'])[:65])}</code>\n"
        f"│ ▸ {sc('Audio Tracks')}: <code>{sess.get('audio_count', 0)}</code>  •  {sc('Subtitles')}: <code>{sess.get('sub_count', 0)}</code>{page_lbl}\n"
        f"│ {sc('Tap any track below to extract losslessly (valid for 10 min).')}\n"
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
    )
    return text, InlineKeyboardMarkup(rows)


@app.on_message(filters.command("extract"))
async def extract_command(client: Client, message: Message):
    if not await check_chat(message, chat="Both"):
        return
    await AddUserToDatabase(client, message)
    _cleanup_expired_sessions()

    media_msg = _get_media_msg(message)
    if not media_msg:
        await message.reply_text(
            f"╭── {bsc('🎛 AUDIO & SUBTITLE EXTRACTOR')}\n"
            f"│ {sc('Reply to any video or MKV/MP4 document with')} <code>/extract</code>\n"
            f"│ {sc('Tap any Audio or Subtitle track button to extract it losslessly.')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    status = await message.reply_text(f"🎛 {bsc('SCANNING AUDIO & SUBTITLE TRACKS...')}")
    workdir = os.path.join(download_dir, f"ext_{message.from_user.id}_{int(time.time())}")
    try:
        in_path = await _download_replied_media(client, media_msg, status, workdir)
        probe = await _probe_media(in_path)
        streams = probe.get("streams") or []
        a_streams = [s for s in streams if s.get("codec_type") == "audio"]
        s_streams = [s for s in streams if s.get("codec_type") == "subtitle"]

        if not a_streams and not s_streams:
            _cleanup_dir(workdir)
            await status.edit_text(f"❌ {bsc('NO AUDIO OR SUBTITLE TRACKS FOUND IN THIS FILE.')}")
            return

        token = secrets.token_hex(6)
        tracks = {}
        ordered_tids = []

        for idx, a in enumerate(a_streams, 1):
            tags = a.get("tags") or {}
            lang_raw = tags.get("language") or tags.get("LANGUAGE") or "und"
            en, _ = _lookup_lang(lang_raw)
            codec = (a.get("codec_name") or "mka").lower()
            title = (tags.get("title") or "")[:18]
            label = f"🎵 A{idx}: {en or lang_raw.upper()} ({codec.upper()})" + (f" • {title}" if title else "")
            tid = f"a{idx}"
            tracks[tid] = {
                "kind": "audio",
                "stream_index": a["index"],
                "codec": codec,
                "lang": en or lang_raw.upper(),
                "label": label,
            }
            ordered_tids.append(tid)

        for idx, sub in enumerate(s_streams, 1):
            tags = sub.get("tags") or {}
            lang_raw = tags.get("language") or tags.get("LANGUAGE") or "und"
            en, _ = _lookup_lang(lang_raw)
            codec = (sub.get("codec_name") or "srt").lower()
            title = (tags.get("title") or "")[:18]
            label = f"💬 S{idx}: {en or lang_raw.upper()} ({codec.upper()})" + (f" • {title}" if title else "")
            tid = f"s{idx}"
            tracks[tid] = {
                "kind": "subtitle",
                "stream_index": sub["index"],
                "codec": codec,
                "lang": en or lang_raw.upper(),
                "label": label,
            }
            ordered_tids.append(tid)

        _MTOOL_SESSIONS[token] = {
            "type": "extract",
            "uid": message.from_user.id,
            "file": in_path,
            "workdir": workdir,
            "tracks": tracks,
            "ordered_tids": ordered_tids,
            "audio_count": len(a_streams),
            "sub_count": len(s_streams),
            "expires": time.time() + _MTOOL_TTL,
        }

        text, kb = _render_extract_page(token, _MTOOL_SESSIONS[token], page=0)
        await status.edit_text(text, reply_markup=kb)
    except Exception as e:
        _cleanup_dir(workdir)
        LOGGER.error(f"Extract scan error: {e}")
        await status.edit_text(f"❌ {bsc('EXTRACT SCAN FAILED')}: <code>{html.escape(str(e)[:400])}</code>")


# =====================================================================
# 6. /rename (or /remux) — Instant Lossless Remux & Rename
# =====================================================================
@app.on_message(filters.command(["rename", "remux"]))
async def rename_command(client: Client, message: Message):
    if not await check_chat(message, chat="Both"):
        return
    await AddUserToDatabase(client, message)

    media_msg = _get_media_msg(message)
    parts = (message.text or "").split(maxsplit=1)
    new_name_raw = parts[1].strip() if len(parts) > 1 else ""

    if not media_msg or not new_name_raw:
        await message.reply_text(
            f"╭── {bsc('🏷 LOSSLESS RENAME & REMUX')}\n"
            f"│ {sc('Reply to any video or document with:')}\n"
            f"│ ▸ <code>/rename My New Movie 1080p.mkv</code>\n"
            f"│ ▸ {sc('Zero re-encoding • Applies your thumbnail, caption & metadata')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    status = await message.reply_text(f"🏷 {bsc('PREPARING LOSSLESS RENAME & REMUX...')}")
    workdir = os.path.join(download_dir, f"ren_{message.from_user.id}_{int(time.time())}")
    out_dir = os.path.join(encode_dir, f"ren_{message.from_user.id}_{int(time.time())}")
    try:
        os.makedirs(out_dir, exist_ok=True)
        in_path = await _download_replied_media(client, media_msg, status, workdir)
        _, in_ext = os.path.splitext(in_path)
        in_ext = in_ext or ".mkv"

        out_name = _sanitize_filename(new_name_raw, os.path.basename(in_path))
        if not os.path.splitext(out_name)[1]:
            out_name += in_ext
        out_path = os.path.join(out_dir, out_name)

        uid = message.from_user.id
        meta_on = await db.get_metadata_w(uid)
        meta_tag = None
        if meta_on:
            meta_tag = await db.get_user_metadata(uid) or await db.get_custom_metadata() or f"Encoded By {BOT_HANDLE}"

        await status.edit_text(f"🏷 {bsc('REMUXING TO')} <code>{html.escape(out_name[:60])}</code>...")
        cmd = ["ffmpeg", "-hide_banner", "-y", "-i", in_path, "-map", "0", "-c", "copy"]
        if meta_tag:
            cmd += [
                "-metadata", f"title={meta_tag}",
                "-metadata:s:v", f"title={meta_tag}",
                "-metadata:s:a", f"title={meta_tag}",
                "-metadata:s:s", f"title={meta_tag}",
            ]
        cmd.append(out_path)

        rc, _, err = await _run_cmd(cmd, timeout=900)
        if rc != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
            # Pure file copy fallback for non-FFmpeg documents
            shutil.copy2(in_path, out_path)

        await upload_to_tg(out_path, message, status)
        await _finish_upload_status(status, message, os.path.basename(out_path))
    except Exception as e:
        LOGGER.error(f"Rename error: {e}")
        await status.edit_text(f"❌ {bsc('RENAME FAILED')}: <code>{html.escape(str(e)[:400])}</code>")
    finally:
        _cleanup_dir(workdir)
        _cleanup_dir(out_dir)


# =====================================================================
# Callback Handler for /mediainfo (.txt) and /extract track buttons
# =====================================================================
@app.on_callback_query(filters.regex("^mtool:"), group=1)
async def media_tools_callbacks(client: Client, cb: CallbackQuery):
    _cleanup_expired_sessions()
    parts = cb.data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    token = parts[2] if len(parts) > 2 else ""

    if action == "noop":
        await cb.answer()
        return
    if action in ("mergego", "mergeclr", "mergecancel", "mergename", "mergelang", "mergepage"):
        await _handle_merge_callback(client, cb, action, token)
        return
    if action == "muxcancel":
        key = (cb.message.chat.id, cb.from_user.id)
        _MUX_SESSIONS.pop(key, None)
        await cb.answer("Cancelled.")
        try:
            await cb.message.delete()
        except Exception:
            pass
        return

    sess = _MTOOL_SESSIONS.get(token)
    if action == "close":
        if sess:
            if cb.from_user.id != sess["uid"]:
                await cb.answer("Only the requester can close this menu.", show_alert=True)
                return
            _MTOOL_SESSIONS.pop(token, None)
            _cleanup_dir(sess.get("workdir"))
        await cb.answer("Closed.")
        try:
            await cb.message.delete()
        except Exception:
            pass
        return

    if not sess:
        await cb.answer("⏳ Session expired. Run the command again.", show_alert=True)
        return

    if cb.from_user.id != sess["uid"]:
        await cb.answer("Only the requester can use these buttons.", show_alert=True)
        return

    try:
        if action == "mitxt":
            doc = memory_file(name=sess["name"], contents=sess["txt"], bytes=True)
            await cb.answer("📄 Sending full MediaInfo report...")
            await cb.message.reply_document(
                document=doc,
                caption=f"📄 {bsc(f'{BOT_NAME} • FULL MEDIAINFO REPORT')}\n<i>⚡ {BOT_HANDLE}</i>",
            )

        elif action == "ext":
            tid = parts[3] if len(parts) > 3 else ""
            track = sess["tracks"].get(tid)
            if not track:
                await cb.answer("Track not found.", show_alert=True)
                return
            await cb.answer(f"Extracting {track['lang']} ({track['codec'].upper()})...")
            await _extract_and_send_track(cb.message, sess["file"], sess["workdir"], track, tid, target_uid=cb.from_user.id)

        elif action == "extpage":
            page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
            text, kb = _render_extract_page(token, sess, page=page)
            await cb.answer()
            try:
                await cb.message.edit_text(text, reply_markup=kb)
            except Exception:
                pass

        elif action == "extallsub":
            sub_items = [(tid, t) for tid, t in sess["tracks"].items() if t["kind"] == "subtitle"]
            if not sub_items:
                await cb.answer("No subtitles available.", show_alert=True)
                return
            await cb.answer(f"Extracting {len(sub_items)} subtitle tracks...")
            for tid, track in sub_items:
                await _extract_and_send_track(cb.message, sess["file"], sess["workdir"], track, tid, target_uid=cb.from_user.id)

    except Exception as e:
        LOGGER.error(f"Media tools callback error ({action}): {e}")
        try:
            await cb.answer(f"Error: {str(e)[:120]}", show_alert=True)
        except Exception:
            pass


async def _extract_and_send_track(msg: Message, in_path: str, workdir: str, track: dict, tid: str, target_uid: int | None = None):
    base = os.path.splitext(os.path.basename(in_path))[0]
    codec = track["codec"]
    ext = _CODEC_EXT_MAP.get(codec, "mka" if track["kind"] == "audio" else "srt")
    out_name = _sanitize_filename(f"{base}_{tid}_{track['lang']}.{ext}")
    out_path = os.path.join(workdir, out_name)

    cmd = [
        "ffmpeg", "-hide_banner", "-y",
        "-i", in_path,
        "-map", f"0:{track['stream_index']}",
    ]
    if track["kind"] == "subtitle" and codec in ("mov_text", "subrip", "srt"):
        cmd += ["-c:s", "srt"]
    else:
        cmd += ["-c", "copy"]
    cmd.append(out_path)

    rc, _, err = await _run_cmd(cmd, timeout=300)
    if rc != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
        raise RuntimeError(err[-250:] if err else f"Failed to extract track {tid}.")

    try:
        kind_upper = track["kind"].upper()
        cap = (
            f"╭── {bsc(f'🎛 EXTRACTED {kind_upper} TRACK')}\n"
            f"│ ▸ {sc('Track')}: <code>{tid.upper()}</code>  •  {sc('Language')}: <code>{html.escape(track['lang'])}</code>\n"
            f"│ ▸ {sc('Codec')}: <code>{codec.upper()}</code>  •  {sc('Size')}: <code>{humanbytes(os.path.getsize(out_path))}</code>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        if target_uid and msg.chat and msg.chat.id != target_uid:
            try:
                await app.send_document(chat_id=target_uid, document=out_path, caption=cap)
            except Exception:
                await msg.reply_document(document=out_path, caption=cap)
        else:
            await msg.reply_document(document=out_path, caption=cap)
    finally:
        if os.path.isfile(out_path):
            try:
                os.remove(out_path)
            except OSError:
                pass


# =====================================================================


# =====================================================================


# =====================================================================


# =====================================================================
# 7. /merge — Pro Interactive Multi-Media Merger (Videos + Audio + Subtitles + Links)
#    • 2-second idle debounce before showing queue & buttons
#    • Detects Audio & Subtitle tracks and prompts for Language before merging
#    • Configurable Output Filename + Post-Process Mode (Metadata / Encode / Compress / Raw)
#    • Strictly sequential 1-by-1 download (User Session for TG + aria2c for URLs)
#    • Pipeline: Download → Lossless Merge/Mux (Live MERGING Bar) → Post-Process → Upload (2GB/4GB Auto-Split)
# =====================================================================
_URL_EXTRACT_RE = re.compile(r"https?://[^\s<>'\"`]+", re.IGNORECASE)
_MERGE_DEBOUNCE_SEC = 2.0

_VIDEO_EXTS = (".mkv", ".mp4", ".mov", ".avi", ".webm", ".ts", ".m4v", ".flv")
_AUDIO_EXTS = (".m4a", ".aac", ".mp3", ".opus", ".ogg", ".ac3", ".eac3", ".flac", ".wav", ".mka", ".dts")
_SUB_EXTS = (".srt", ".ass", ".ssa", ".vtt", ".sub", ".sup")

_EN_CM_FLAG_RE = re.compile(r"(?:^|\s)-{1,2}(?:en|encode|cm|compress)(?=\s|$)", re.IGNORECASE)

_LANG_PRESETS = [
    [("🇮🇳 Telugu", "tel"), ("🇮🇳 Hindi", "hin"), ("🇮🇳 Tamil", "tam")],
    [("🇬🇧 English", "eng"), ("🇯🇵 Japanese", "jpn"), ("🇮🇳 Malayalam", "mal")],
    [("🇮🇳 Kannada", "kan"), ("🌐 Undetermined", "und")],
]


def _is_video_like(msg: Message) -> bool:
    if not msg:
        return False
    if msg.video or msg.animation:
        return True
    if msg.document:
        mime = (msg.document.mime_type or "").lower()
        fname = (msg.document.file_name or "").lower()
        if mime.startswith("video/") or fname.endswith(_VIDEO_EXTS):
            return True
    return False


def _is_audio_like(msg: Message) -> bool:
    if not msg:
        return False
    if msg.audio:
        return True
    if msg.document:
        mime = (msg.document.mime_type or "").lower()
        fname = (msg.document.file_name or "").lower()
        if mime.startswith("audio/") or fname.endswith(_AUDIO_EXTS):
            return True
    return False


def _is_sub_like(msg: Message) -> bool:
    if not msg or not msg.document:
        return False
    fname = (msg.document.file_name or "").lower()
    return fname.endswith(_SUB_EXTS)


def _classify_tg_msg(msg: Message) -> str | None:
    if _is_video_like(msg):
        return "video"
    if _is_audio_like(msg):
        return "audio"
    if _is_sub_like(msg):
        return "sub"
    return None


def _classify_url(url: str) -> str:
    clean = url.split("?")[0].lower()
    if clean.endswith(_AUDIO_EXTS):
        return "audio"
    if clean.endswith(_SUB_EXTS):
        return "sub"
    return "video"


def _msg_file_size(msg: Message) -> int:
    for attr in ("video", "document", "audio", "animation"):
        obj = getattr(msg, attr, None)
        if obj and getattr(obj, "file_size", None):
            return int(obj.file_size)
    return 0


def _extract_urls_from_text(text: str) -> list[str]:
    if not text:
        return []
    return [u.rstrip(".,);]") for u in _URL_EXTRACT_RE.findall(text)]


def _url_short_label(url: str) -> str:
    tail = url.split("?")[0].rstrip("/").split("/")[-1]
    return tail[:46] if tail else url[:46]


def _next_unlabeled_track_idx(msess: dict) -> int | None:
    for idx, it in enumerate(msess["items"]):
        if it.get("media_type") in ("audio", "sub") and not it.get("lang"):
            return idx
    return None


def _render_merge_panel(msess: dict) -> tuple[str, InlineKeyboardMarkup]:
    items = msess["items"]
    known_size = sum(it.get("size", 0) for it in items)
    token = msess["token"]
    out_name = msess["out_name"]
    post_mode = msess.get("post_mode")  # None (lossless), "encode" (-en), or "compress" (-cm)
    qualities = msess.get("qualities") or [None]
    codec_ov = msess.get("codec")

    if post_mode in ("encode", "compress"):
        q_lbl = ", ".join(format_quality_label(q, post_mode, codec_ov) for q in qualities)
        mode_lbl = f"Merge → {q_lbl}"
    else:
        mode_lbl = "Lossless Merge + Metadata (Zero Re-Encode)"

    v_cnt = sum(1 for it in items if it.get("media_type") == "video")
    a_cnt = sum(1 for it in items if it.get("media_type") == "audio")
    s_cnt = sum(1 for it in items if it.get("media_type") == "sub")

    counts_str = f"🎬 {v_cnt}"
    if a_cnt:
        counts_str += f"  •  🎵 {a_cnt}"
    if s_cnt:
        counts_str += f"  •  💬 {s_cnt}"

    lines = [
        f"╭── {bsc(f'🧩 {BOT_NAME} • PRO MEDIA MERGER')}",
        f"│ ▸ {sc('Output Name')}: <code>{html.escape(out_name)}</code>",
        f"│ ▸ {sc('Queued (In Order)')}: <code>{len(items)}</code> ({counts_str})"
        + (f"  •  <code>{humanbytes(known_size)}</code>" if known_size > 0 else ""),
        f"│ ▸ {sc('Pipeline')}: <code>{html.escape(mode_lbl)}</code>",
    ]
    per_page = 10
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    page = max(0, min(int(msess.get("page", total_pages - 1)), total_pages - 1))
    msess["page"] = page

    if items:
        start_i = page * per_page
        chunk = items[start_i : start_i + per_page]
        page_hdr = f" ({sc('Page')} {page + 1}/{total_pages})" if total_pages > 1 else ""
        lines.append(f"│{page_hdr}")
        for idx, it in enumerate(chunk, start_i + 1):
            mtype = it.get("media_type", "video")
            if it["kind"] == "url":
                badge = "🔗🎵" if mtype == "audio" else ("🔗💬" if mtype == "sub" else "🔗")
            else:
                badge = "🎵" if mtype == "audio" else ("💬" if mtype == "sub" else "📹")
            sz = f" (<code>{humanbytes(it['size'])}</code>)" if it.get("size", 0) > 0 else ""
            lang_s = f" [<code>{it['lang'].upper()}</code>]" if it.get("lang") else ""
            lines.append(f"│ <code>{idx:02d}.</code> {badge} {html.escape(it['name'][:40])}{lang_s}{sz}")
        lines.append(f"│\n│ <i>{sc('Send more videos, audio, subtitles, or links to append, or tap Merge Now.')}</i>")
    else:
        lines.append(f"│ {sc('Send videos, audio tracks, subtitles, or direct links now (in order).')}")
        lines.append(f"│ <i>{sc('Queue list & buttons will appear 2s after you finish sending.')}</i>")

    lines.append(f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>")

    rows = []
    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(btn("⬅️ Prev", callback_data=f"mtool:mergepage:{token}:{page - 1}", style="primary"))
        nav.append(btn(f"📄 {page + 1}/{total_pages}", callback_data="mtool:noop:0"))
        if page + 1 < total_pages:
            nav.append(btn("Next ➡️", callback_data=f"mtool:mergepage:{token}:{page + 1}", style="primary"))
        rows.append(nav)
    if len(items) >= 2 and v_cnt >= 1:
        rows.append([btn(f"🚀 Merge Now ({len(items)} Items)", callback_data=f"mtool:mergego:{token}", style="success")])
    rows.append([
        btn("📝 Output Filename", callback_data=f"mtool:mergename:{token}", style="primary"),
        btn("🧹 Clear List", callback_data=f"mtool:mergeclr:{token}", style="primary"),
    ])
    rows.append([btn("✖️ Cancel", callback_data=f"mtool:mergecancel:{token}", style="danger")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def _render_lang_prompt(msess: dict, item_idx: int) -> tuple[str, InlineKeyboardMarkup]:
    it = msess["items"][item_idx]
    token = msess["token"]
    kind_lbl = "AUDIO TRACK" if it.get("media_type") == "audio" else "SUBTITLE TRACK"
    icon = "🎵" if it.get("media_type") == "audio" else "💬"

    text = (
        f"╭── {bsc(f'🌐 SELECT LANGUAGE FOR {kind_lbl}')}\n"
        f"│ ▸ {sc('Item')} <code>#{item_idx + 1}</code>: {icon} <code>{html.escape(it['name'][:55])}</code>\n"
        f"│ {sc('Tap a language below or type a 3-letter ISO code (e.g.')} <code>tel</code>, <code>hin</code>, <code>eng</code>{sc(').')}\n"
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
    )
    rows = []
    for preset_row in _LANG_PRESETS:
        rows.append([
            btn(lbl, callback_data=f"mtool:mergelang:{token}:{item_idx}:{code}", style="primary")
            for lbl, code in preset_row
        ])
    rows.append([btn("✖️ Cancel", callback_data=f"mtool:mergecancel:{token}", style="danger")])
    return text, InlineKeyboardMarkup(rows)


def _schedule_merge_debounce(client: Client, key: tuple, msess: dict):
    old_task = msess.get("debounce_task")
    if old_task and not old_task.done():
        old_task.cancel()

    async def _wait_and_show():
        try:
            await asyncio.sleep(_MERGE_DEBOUNCE_SEC)
        except asyncio.CancelledError:
            return
        cur = _MERGE_SESSIONS.get(key)
        if (
            not cur
            or cur.get("token") != msess["token"]
            or cur.get("running")
            or cur.get("awaiting_name")
            or cur.get("awaiting_lang_idx") is not None
        ):
            return
        text, kb = _render_merge_panel(cur)
        panel = cur.get("panel_msg")
        if panel is not None:
            try:
                await panel.delete()
            except Exception:
                pass
        try:
            cur["panel_msg"] = await client.send_message(
                chat_id=cur["chat_id"],
                text=text,
                reply_markup=kb,
                disable_web_page_preview=True,
            )
        except Exception as e:
            LOGGER.warning(f"Failed to send debounced merge panel: {e}")

    msess["debounce_task"] = asyncio.create_task(_wait_and_show())


@app.on_message(filters.command("merge"))
async def merge_command(client: Client, message: Message):
    if not await check_chat(message, chat="Both"):
        return
    await AddUserToDatabase(client, message)

    raw_text = (message.text or "").strip()
    parts = raw_text.split(maxsplit=1)
    arg_str = parts[1].strip() if len(parts) > 1 else ""
    init_urls = _extract_urls_from_text(arg_str)

    parsed = parse_command_flags(raw_text)
    has_en_cm = bool(_EN_CM_FLAG_RE.search(arg_str))
    post_mode = parsed["mode"] if has_en_cm else None
    qualities = parsed["qualities"] if has_en_cm else [None]
    codec_ov = parsed["codec"] if has_en_cm else None

    name_arg = parsed.get("custom_name") or ""
    if not name_arg and not init_urls and not has_en_cm and arg_str and not arg_str.startswith("-"):
        name_arg = arg_str

    out_name = (
        _sanitize_filename(name_arg, f"{BOT_NAME}_Merged_{int(time.time())}.mkv")
        if name_arg
        else f"{BOT_NAME}_Merged_{int(time.time())}.mkv"
    )
    if not os.path.splitext(out_name)[1]:
        out_name += ".mkv"

    uid = message.from_user.id
    key = (message.chat.id, uid)
    prev = _MERGE_SESSIONS.pop(key, None)
    if prev and prev.get("debounce_task") and not prev["debounce_task"].done():
        prev["debounce_task"].cancel()

    token = secrets.token_hex(6)
    items = []

    if message.reply_to_message:
        rm = message.reply_to_message
        mtype = _classify_tg_msg(rm)
        if mtype:
            items.append({
                "kind": "tg",
                "media_type": mtype,
                "msg": rm,
                "name": _media_display_name(rm),
                "size": _msg_file_size(rm),
                "lang": None,
            })
        else:
            for u in _extract_urls_from_text(rm.text or rm.caption or ""):
                items.append({
                    "kind": "url",
                    "media_type": _classify_url(u),
                    "url": u,
                    "name": _url_short_label(u),
                    "size": 0,
                    "lang": None,
                })

    for u in init_urls:
        items.append({
            "kind": "url",
            "media_type": _classify_url(u),
            "url": u,
            "name": _url_short_label(u),
            "size": 0,
            "lang": None,
        })

    msess = {
        "token": token,
        "uid": uid,
        "chat_id": message.chat.id,
        "origin_msg": message,
        "out_name": out_name,
        "post_mode": post_mode,
        "qualities": qualities,
        "codec": codec_ov,
        "items": items,
        "expires": time.time() + _MTOOL_TTL,
        "panel_msg": None,
        "running": False,
        "awaiting_name": False,
        "awaiting_lang_idx": None,
        "debounce_task": None,
    }
    _MERGE_SESSIONS[key] = msess

    if items:
        _schedule_merge_debounce(client, key, msess)
    else:
        if post_mode in ("encode", "compress"):
            q_lbl = ", ".join(format_quality_label(q, post_mode, codec_ov) for q in qualities)
            pipe_lbl = f"Merge → {q_lbl}"
        else:
            pipe_lbl = "Lossless Merge + Metadata (Zero Re-Encode)"
        msess["panel_msg"] = await message.reply_text(
            f"╭── {bsc(f'🧩 {BOT_NAME} • PRO MEDIA MERGER')}\n"
            f"│ {sc('Send your videos, audio tracks, subtitles, or direct links in exact sequence.')}\n"
            f"│ ▸ {sc('Output Name')}: <code>{html.escape(out_name)}</code>\n"
            f"│ ▸ {sc('Pipeline')}: <code>{html.escape(pipe_lbl)}</code>\n"
            f"│ <i>{sc('Once you finish sending (2s pause), the ordered queue & Merge Now buttons will appear automatically.')}</i>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
            reply_markup=InlineKeyboardMarkup([
                [
                    btn("📝 Output Filename", callback_data=f"mtool:mergename:{token}", style="primary"),
                    btn("✖️ Cancel", callback_data=f"mtool:mergecancel:{token}", style="danger"),
                ]
            ]),
        )


async def _start_or_prompt_merge(client: Client, key: tuple, msess: dict, status_msg: Message):
    """Check if any audio/subtitle items need a language tag before starting the merge."""
    next_idx = _next_unlabeled_track_idx(msess)
    if next_idx is not None:
        msess["awaiting_lang_idx"] = next_idx
        msess["expires"] = time.time() + _MTOOL_TTL
        text, kb = _render_lang_prompt(msess, next_idx)
        try:
            await status_msg.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
        except Exception:
            msess["panel_msg"] = await client.send_message(msess["chat_id"], text, reply_markup=kb)
        return

    msess["awaiting_lang_idx"] = None
    msess["running"] = True
    _MERGE_SESSIONS.pop(key, None)
    asyncio.create_task(_execute_video_merge(client, status_msg, msess))


async def _handle_merge_callback(client: Client, cb: CallbackQuery, action: str, token: str):
    key = (cb.message.chat.id, cb.from_user.id)
    msess = _MERGE_SESSIONS.get(key)
    if not msess or msess.get("token") != token:
        await cb.answer("⏳ Merge session expired or belongs to another user.", show_alert=True)
        return

    if action == "mergecancel":
        if msess.get("running"):
            await cb.answer("Merge is already running!", show_alert=True)
            return
        if msess.get("debounce_task") and not msess["debounce_task"].done():
            msess["debounce_task"].cancel()
        _MERGE_SESSIONS.pop(key, None)
        await cb.answer("Merge cancelled.")
        try:
            await cb.message.delete()
        except Exception:
            pass
        return

    if action == "mergename":
        if msess.get("running"):
            await cb.answer("Merge is already running!", show_alert=True)
            return
        msess["awaiting_name"] = True
        msess["expires"] = time.time() + _MTOOL_TTL
        await cb.answer("Send your desired output filename now.")
        try:
            await cb.message.edit_text(
                f"╭── {bsc('📝 SET MERGE OUTPUT FILENAME')}\n"
                f"│ ▸ {sc('Current')}: <code>{html.escape(msess['out_name'])}</code>\n"
                f"│ {sc('Send the new filename now (example:')} <code>My Movie 1080p.mkv</code>{sc(').')}\n"
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
                reply_markup=InlineKeyboardMarkup([[btn("✖️ Cancel", callback_data=f"mtool:mergecancel:{token}", style="danger")]]),
            )
        except Exception:
            pass
        return

    if action == "mergepage":
        cb_parts = cb.data.split(":")
        new_page = int(cb_parts[3]) if len(cb_parts) > 3 and cb_parts[3].isdigit() else 0
        msess["page"] = new_page
        text, kb = _render_merge_panel(msess)
        await cb.answer()
        try:
            await cb.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
        except Exception:
            pass
        return

    if action == "mergeclr":
        if msess.get("running"):
            await cb.answer("Merge is already running!", show_alert=True)
            return
        msess["items"].clear()
        msess["awaiting_name"] = False
        msess["awaiting_lang_idx"] = None
        msess["expires"] = time.time() + _MTOOL_TTL
        text, kb = _render_merge_panel(msess)
        await cb.answer("🧹 Merge list cleared.")
        try:
            await cb.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
        except Exception:
            pass
        return

    if action == "mergelang":
        cb_parts = cb.data.split(":")
        try:
            item_idx = int(cb_parts[3])
            lang_code = cb_parts[4].strip().lower()
        except Exception:
            await cb.answer("Invalid language selection.", show_alert=True)
            return
        if 0 <= item_idx < len(msess["items"]):
            msess["items"][item_idx]["lang"] = lang_code
        await cb.answer(f"✅ Language set: {lang_code.upper()}")
        await _start_or_prompt_merge(client, key, msess, cb.message)
        return

    if action == "mergego":
        if msess.get("running"):
            await cb.answer("Merge is already in progress!", show_alert=True)
            return
        v_cnt = sum(1 for it in msess["items"] if it.get("media_type") == "video")
        if len(msess["items"]) < 2 or v_cnt < 1:
            await cb.answer("Add at least 1 video + 1 more video/audio/subtitle!", show_alert=True)
            return
        if msess.get("debounce_task") and not msess["debounce_task"].done():
            msess["debounce_task"].cancel()
        await cb.answer("🚀 Checking tracks & starting merge...")
        await _start_or_prompt_merge(client, key, msess, cb.message)


async def _download_tg_item_sequential(
    client: Client,
    media_msg: Message,
    status: Message,
    part_dir: str,
    idx: int,
    total_items: int,
) -> str:
    """
    Download a Telegram media item sequentially.
    Uses active cbgram User Session (4GB max-speed) when configured, bridging via
    Log/Dump channel automatically if in a private Bot DM, and falling back cleanly to Bot cbgram.
    """
    os.makedirs(part_dir, exist_ok=True)
    fname = _sanitize_filename(_media_display_name(media_msg), f"part_{idx:02d}.mkv")
    dest = os.path.join(part_dir, fname)
    label = f"Downloading [{idx}/{total_items}] {fname[:28]}"

    user_client = await get_user_client()
    if user_client is not None:
        bridge_msg = None
        bridge_ch = None
        try:
            target_msg = None
            try:
                fetched = await user_client.get_messages(media_msg.chat.id, message_ids=media_msg.id)
                if fetched and not getattr(fetched, "empty", False) and (fetched.video or fetched.document or fetched.audio or fetched.animation):
                    target_msg = fetched
            except Exception:
                target_msg = None

            if target_msg is None:
                targets = await _get_target_channels()
                if targets:
                    bridge_ch = targets[0]
                    copied = await app.copy_message(
                        chat_id=bridge_ch,
                        from_chat_id=media_msg.chat.id,
                        message_id=media_msg.id,
                    )
                    if copied:
                        bridge_msg = copied
                        fetched = await user_client.get_messages(bridge_ch, message_ids=copied.id)
                        if fetched and not getattr(fetched, "empty", False):
                            target_msg = fetched

            if target_msg is not None:
                c_time = time.time()
                path = await user_client.download_media(
                    target_msg,
                    file_name=dest,
                    progress=progress_for_pyrogram,
                    progress_args=(f"🚀 {label} (Session)", status, c_time),
                )
                if path and os.path.isfile(path) and os.path.getsize(path) > 0:
                    return path
        except Exception as ue:
            LOGGER.warning(f"User Session download failed for part {idx}, falling back to Bot cbgram: {ue}")
        finally:
            if bridge_msg and bridge_ch:
                try:
                    await app.delete_messages(bridge_ch, bridge_msg.id)
                except Exception:
                    pass

    c_time = time.time()
    path = await client.download_media(
        media_msg,
        file_name=dest,
        progress=progress_for_pyrogram,
        progress_args=(f"📥 {label}", status, c_time),
    )
    if not path or not os.path.isfile(path):
        raise RuntimeError(f"Failed to download part {idx}/{total_items} from Telegram.")
    return path


async def _run_ffmpeg_with_merge_bar(
    cmd: list,
    out_path: str,
    total_dur: float,
    total_in_bytes: int,
    status: Message,
    stage_title: str,
):
    """Run an FFmpeg lossless merge/mux command while streaming live MERGING progress."""
    full_cmd = cmd[:-1] + ["-progress", "pipe:1", "-nostats", cmd[-1]]
    proc = await asyncio.create_subprocess_exec(
        *full_cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    start_t = time.time()
    last_edit = 0.0
    cur_us = 0
    cur_size = 0

    try:
        await status.edit_text(
            _render_standalone_bar(
                stage_title,
                0.0,
                "0 B",
                humanbytes(total_in_bytes),
                "Starting...",
                "0s",
                "Calculating...",
            )
        )
    except Exception:
        pass

    stderr_chunks = []

    async def _drain_stderr():
        while True:
            chunk = await proc.stderr.read(4096)
            if not chunk:
                break
            stderr_chunks.append(chunk)

    stderr_task = asyncio.create_task(_drain_stderr())

    while True:
        raw_line = await proc.stdout.readline()
        if not raw_line:
            break
        line = raw_line.decode("utf-8", errors="replace").strip()
        if line.startswith("out_time_us="):
            try:
                cur_us = max(0, int(line.split("=", 1)[1]))
            except ValueError:
                pass
        elif line.startswith("total_size="):
            try:
                cur_size = max(0, int(line.split("=", 1)[1]))
            except ValueError:
                pass
        elif line.startswith("progress="):
            now = time.time()
            is_end = line.endswith("end")
            if is_end or (now - last_edit) >= 3.5:
                last_edit = now
                elapsed = max(0.1, now - start_t)
                cur_sec = cur_us / 1_000_000.0
                if is_end:
                    pct = 100.0
                elif total_dur > 0:
                    pct = min(99.5, (cur_sec / total_dur) * 100.0)
                elif total_in_bytes > 0 and cur_size > 0:
                    pct = min(99.5, (cur_size / total_in_bytes) * 100.0)
                else:
                    pct = 0.0

                out_bytes = cur_size or (os.path.getsize(out_path) if os.path.isfile(out_path) else 0)
                spd_bps = out_bytes / elapsed if out_bytes > 0 else 0.0
                rem_bytes = max(0, total_in_bytes - out_bytes)
                eta_s = (rem_bytes / spd_bps) if spd_bps > 0 else 0.0

                try:
                    await status.edit_text(
                        _render_standalone_bar(
                            stage_title,
                            pct,
                            humanbytes(out_bytes),
                            humanbytes(total_in_bytes),
                            f"{humanbytes(spd_bps)}/s",
                            TimeFormatter(elapsed),
                            TimeFormatter(eta_s) if not is_end else "0s",
                        )
                    )
                except Exception:
                    pass

    await proc.wait()
    await stderr_task
    err_text = b"".join(stderr_chunks).decode("utf-8", errors="replace")
    if proc.returncode != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
        raise RuntimeError(
            f"{stage_title} failed (re-encoding is disabled during merge). "
            + (err_text[-260:] if err_text else "")
        )


async def _execute_video_merge(client: Client, status: Message, msess: dict):
    uid = msess["uid"]
    items = msess["items"]
    out_name = msess["out_name"]
    post_mode = msess.get("post_mode")
    qualities = msess.get("qualities") or [None]
    codec_ov = msess.get("codec")
    origin_msg = msess["origin_msg"]

    workdir = os.path.join(download_dir, f"merge_{uid}_{int(time.time())}")
    out_dir = os.path.join(encode_dir, f"merge_{uid}_{int(time.time())}")
    extra_encoded_path = None
    try:
        os.makedirs(workdir, exist_ok=True)
        os.makedirs(out_dir, exist_ok=True)

        video_files = []
        audio_tracks = []   # list of (path, lang)
        sub_tracks = []     # list of (path, lang)

        # ── STAGE 1: STRICTLY SEQUENTIAL 1-BY-1 DOWNLOAD ──
        for idx, it in enumerate(items, 1):
            part_dir = os.path.join(workdir, f"p{idx:03d}")
            os.makedirs(part_dir, exist_ok=True)
            if it["kind"] == "url":
                try:
                    await status.edit_text(
                        f"╭── {bsc(f'🔗 DOWNLOADING LINK [{idx}/{len(items)}]')}\n"
                        f"│ ▸ {sc('Source')}: <code>{html.escape(it['name'][:60])}</code>\n"
                        f"│ ▸ {sc('Engine')}: <code>aria2c (Sequential)</code>\n"
                        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
                    )
                except Exception:
                    pass
                p = await handle_url(it["url"], part_dir, status, auto_name=True)
            else:
                p = await _download_tg_item_sequential(client, it["msg"], status, part_dir, idx, len(items))

            mtype = it.get("media_type", "video")
            low_p = p.lower()
            if mtype == "video" and low_p.endswith(_AUDIO_EXTS):
                mtype = "audio"
            elif mtype == "video" and low_p.endswith(_SUB_EXTS):
                mtype = "sub"

            if mtype == "audio":
                audio_tracks.append((p, it.get("lang") or "und"))
            elif mtype == "sub":
                sub_tracks.append((p, it.get("lang") or "eng"))
            else:
                video_files.append(p)

        if not video_files:
            raise RuntimeError("At least one video file is required to merge.")

        # Apply active metadata tag losslessly when metadata is enabled in /settings
        meta_tag = None
        if post_mode is None:
            meta_on = await db.get_metadata_w(uid)
            if meta_on:
                meta_tag = await db.get_user_metadata(uid) or await db.get_custom_metadata() or f"Encoded By {BOT_HANDLE}"

        # ── STAGE 2: LOSSLESS MERGE (VIDEOS) + AUDIO/SUBTITLE MUXING ──
        has_extra_tracks = bool(audio_tracks or sub_tracks)
        merged_video_path = video_files[0]

        if len(video_files) >= 2:
            list_txt = os.path.join(workdir, "concat_list.txt")
            with open(list_txt, "w", encoding="utf-8") as lf:
                for p in video_files:
                    escaped = os.path.abspath(p).replace("'", "'\\''")
                    lf.write(f"file '{escaped}'\n")

            total_dur = sum(get_duration(p) or 0 for p in video_files)
            total_in_bytes = sum(os.path.getsize(p) for p in video_files if os.path.isfile(p))
            concat_out = os.path.join(workdir, "concat_base.mkv") if has_extra_tracks else os.path.join(out_dir, out_name)

            cmd_concat = [
                "ffmpeg", "-hide_banner", "-y",
                "-f", "concat", "-safe", "0",
                "-i", list_txt,
                "-map", "0",
                "-c", "copy",
                "-fflags", "+genpts",
            ]
            if not has_extra_tracks and meta_tag:
                cmd_concat += [
                    "-metadata", f"title={meta_tag}",
                    "-metadata:s:v", f"title={meta_tag}",
                    "-metadata:s:a", f"title={meta_tag}",
                    "-metadata:s:s", f"title={meta_tag}",
                ]
            cmd_concat.append(concat_out)

            await _run_ffmpeg_with_merge_bar(
                cmd_concat, concat_out, total_dur, total_in_bytes, status, f"MERGING ({len(video_files)} VIDEOS)"
            )
            merged_video_path = concat_out

        final_path = merged_video_path

        if has_extra_tracks:
            probe = await _probe_media(merged_video_path)
            base_streams = probe.get("streams") or []
            existing_a = sum(1 for s in base_streams if s.get("codec_type") == "audio")
            existing_s = sum(1 for s in base_streams if s.get("codec_type") == "subtitle")

            mux_out = os.path.join(out_dir, out_name)
            cmd_mux = ["ffmpeg", "-hide_banner", "-y", "-i", merged_video_path]
            map_args = ["-map", "0"]
            meta_args = []

            inp_idx = 1
            for a_path, a_lang in audio_tracks:
                cmd_mux += ["-i", a_path]
                map_args += ["-map", f"{inp_idx}:a:0"]
                meta_args += [f"-metadata:s:a:{existing_a}", f"language={a_lang}"]
                existing_a += 1
                inp_idx += 1

            for s_path, s_lang in sub_tracks:
                cmd_mux += ["-i", s_path]
                map_args += ["-map", f"{inp_idx}:0"]
                meta_args += [f"-metadata:s:s:{existing_s}", f"language={s_lang}"]
                existing_s += 1
                inp_idx += 1

            cmd_mux += map_args + ["-c", "copy"] + meta_args
            if meta_tag:
                cmd_mux += [
                    "-metadata", f"title={meta_tag}",
                    "-metadata:s:v", f"title={meta_tag}",
                ]
            cmd_mux.append(mux_out)

            mux_dur = get_duration(merged_video_path) or 0
            mux_bytes = os.path.getsize(merged_video_path) + sum(
                os.path.getsize(p) for p, _ in (audio_tracks + sub_tracks) if os.path.isfile(p)
            )
            await _run_ffmpeg_with_merge_bar(
                cmd_mux, mux_out, mux_dur, mux_bytes, status, "MERGING AUDIO & SUBS"
            )
            final_path = mux_out
        elif len(video_files) == 1:
            # Edge case: 1 video only (already copied if metadata requested)
            target_out = os.path.join(out_dir, out_name)
            if final_path != target_out:
                shutil.move(final_path, target_out)
                final_path = target_out

        # Free downloaded parts before post-processing / uploading
        _cleanup_dir(workdir)

        # ── STAGE 3 & 4: ENCODE/COMPRESS ONLY WHEN -en OR -cm WAS USED, THEN UPLOAD ──
        if post_mode in ("encode", "compress"):
            multi_q = len(qualities) > 1
            for q_idx, q_res in enumerate(qualities, 1):
                q_lbl = format_quality_label(q_res, post_mode, codec_ov)
                pass_info = f"Pass {q_idx}/{len(qualities)} • {q_lbl}" if multi_q else q_lbl
                try:
                    await status.edit_text(
                        f"╭── {bsc(f'⚙️ POST-MERGE {post_mode.upper()}')}\n"
                        f"│ ▸ {sc('File')}: <code>{html.escape(os.path.basename(final_path)[:60])}</code>\n"
                        f"│ ▸ {sc('Target')}: <code>{html.escape(pass_info)}</code>\n"
                        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
                    )
                except Exception:
                    pass
                enc_out = await run_encode(
                    final_path,
                    origin_msg,
                    status,
                    mode=post_mode,
                    res_override=q_res,
                    pass_info=pass_info,
                    custom_name=out_name,
                    multi_quality=multi_q,
                    codec_override=codec_ov,
                )
                if not enc_out or not os.path.isfile(enc_out):
                    raise RuntimeError(get_last_encode_error() or f"Post-merge {post_mode} failed.")
                extra_encoded_path = enc_out
                await upload_to_tg(enc_out, origin_msg, status)
                if os.path.isfile(enc_out):
                    try:
                        os.remove(enc_out)
                    except OSError:
                        pass
                extra_encoded_path = None
        else:
            await upload_to_tg(final_path, origin_msg, status)
        await _finish_upload_status(status, origin_msg, os.path.basename(final_path))
    except Exception as e:
        LOGGER.error(f"Merge error: {e}")
        await status.edit_text(f"❌ {bsc('MERGE FAILED')}: <code>{html.escape(str(e)[:400])}</code>")
    finally:
        _cleanup_dir(workdir)
        _cleanup_dir(out_dir)
        if extra_encoded_path and os.path.isfile(extra_encoded_path):
            try:
                os.remove(extra_encoded_path)
            except OSError:
                pass


# 8. /addsub & 9. /addaudio — Instant Lossless Subtitle & Audio Muxers
# =====================================================================
@app.on_message(filters.command("addsub"))
async def addsub_command(client: Client, message: Message):
    if not await check_chat(message, chat="Both"):
        return
    await AddUserToDatabase(client, message)

    media_msg = _get_media_msg(message)
    if not media_msg or not _is_video_like(media_msg):
        await message.reply_text(
            f"╭── {bsc('💬 LOSSLESS SUBTITLE MUXER')}\n"
            f"│ {sc('Reply to any video with')} <code>/addsub [lang]</code>\n"
            f"│ <i>{sc('Example')}:</i> <code>/addsub eng</code> {sc('or')} <code>/addsub tel</code>\n"
            f"│ {sc('Then send your')} <code>.srt</code> / <code>.ass</code> / <code>.vtt</code> {sc('file.')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    parts = (message.text or "").split()
    lang = re.sub(r"[^a-zA-Z]", "", parts[1])[:3].lower() if len(parts) > 1 else "eng"
    lang = lang or "eng"

    key = (message.chat.id, message.from_user.id)
    panel = await message.reply_text(
        f"╭── {bsc('💬 SEND SUBTITLE FILE NOW')}\n"
        f"│ ▸ {sc('Video')}: <code>{html.escape(_media_display_name(media_msg)[:60])}</code>\n"
        f"│ ▸ {sc('Language Tag')}: <code>{lang.upper()}</code>\n"
        f"│ {sc('Upload your')} <code>.srt</code> / <code>.ass</code> / <code>.vtt</code> {sc('file within 120s.')}\n"
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
        reply_markup=InlineKeyboardMarkup([[btn("✖️ Cancel", callback_data="mtool:muxcancel:0", style="danger")]]),
    )
    _MUX_SESSIONS[key] = {
        "mode": "sub",
        "video_msg": media_msg,
        "origin_msg": message,
        "panel_msg": panel,
        "lang": lang,
        "expires": time.time() + 120,
    }


@app.on_message(filters.command("addaudio"))
async def addaudio_command(client: Client, message: Message):
    if not await check_chat(message, chat="Both"):
        return
    await AddUserToDatabase(client, message)

    media_msg = _get_media_msg(message)
    if not media_msg or not _is_video_like(media_msg):
        await message.reply_text(
            f"╭── {bsc('🎵 LOSSLESS AUDIO TRACK MUXER')}\n"
            f"│ {sc('Reply to any video with')} <code>/addaudio [lang]</code>\n"
            f"│ <i>{sc('Example')}:</i> <code>/addaudio tel</code> {sc('or')} <code>/addaudio hin</code>\n"
            f"│ {sc('Then send your')} <code>.m4a</code> / <code>.aac</code> / <code>.mp3</code> / <code>.opus</code> / <code>.ac3</code> {sc('file.')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    parts = (message.text or "").split()
    lang = re.sub(r"[^a-zA-Z]", "", parts[1])[:3].lower() if len(parts) > 1 else "und"
    lang = lang or "und"

    key = (message.chat.id, message.from_user.id)
    panel = await message.reply_text(
        f"╭── {bsc('🎵 SEND AUDIO FILE NOW')}\n"
        f"│ ▸ {sc('Video')}: <code>{html.escape(_media_display_name(media_msg)[:60])}</code>\n"
        f"│ ▸ {sc('Language Tag')}: <code>{lang.upper()}</code>\n"
        f"│ {sc('Upload your audio track within 120s (lossless mux).')}\n"
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
        reply_markup=InlineKeyboardMarkup([[btn("✖️ Cancel", callback_data="mtool:muxcancel:0", style="danger")]]),
    )
    _MUX_SESSIONS[key] = {
        "mode": "audio",
        "video_msg": media_msg,
        "origin_msg": message,
        "panel_msg": panel,
        "lang": lang,
        "expires": time.time() + 120,
    }


@app.on_message(filters.incoming, group=4)
async def media_tools_collector(client: Client, message: Message):
    if not message.from_user or not message.chat:
        return
    if message.text and message.text.startswith("/"):
        return

    key = (message.chat.id, message.from_user.id)

    # 1. Active /merge collector (videos + audio + subtitles + links + filename + custom language)
    msess = _MERGE_SESSIONS.get(key)
    if msess and not msess.get("running"):
        if time.time() > msess.get("expires", 0):
            if msess.get("debounce_task") and not msess["debounce_task"].done():
                msess["debounce_task"].cancel()
            _MERGE_SESSIONS.pop(key, None)
        else:
            # Handle custom language code typed for an audio/subtitle track
            if msess.get("awaiting_lang_idx") is not None and message.text:
                lang_idx = msess["awaiting_lang_idx"]
                code = re.sub(r"[^a-zA-Z]", "", message.text.strip())[:3].lower() or "und"
                if 0 <= lang_idx < len(msess["items"]):
                    msess["items"][lang_idx]["lang"] = code
                msess["awaiting_lang_idx"] = None
                await _start_or_prompt_merge(client, key, msess, msess["panel_msg"])
                return

            # Handle Output Filename input
            if msess.get("awaiting_name") and message.text:
                raw_name = message.text.strip()
                new_name = _sanitize_filename(raw_name, msess["out_name"])
                if not os.path.splitext(new_name)[1]:
                    _, old_ext = os.path.splitext(msess["out_name"])
                    new_name += old_ext or ".mkv"
                msess["out_name"] = new_name
                msess["awaiting_name"] = False
                msess["expires"] = time.time() + _MTOOL_TTL
                text, kb = _render_merge_panel(msess)
                panel = msess.get("panel_msg")
                try:
                    await panel.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
                except Exception:
                    msess["panel_msg"] = await message.reply_text(text, reply_markup=kb, disable_web_page_preview=True)
                return

            added = False
            mtype = _classify_tg_msg(message)
            if mtype:
                msess["items"].append({
                    "kind": "tg",
                    "media_type": mtype,
                    "msg": message,
                    "name": _media_display_name(message),
                    "size": _msg_file_size(message),
                    "lang": None,
                })
                added = True
            else:
                urls = _extract_urls_from_text(message.text or message.caption or "")
                for u in urls:
                    msess["items"].append({
                        "kind": "url",
                        "media_type": _classify_url(u),
                        "url": u,
                        "name": _url_short_label(u),
                        "size": 0,
                        "lang": None,
                    })
                    added = True

            if added:
                msess["expires"] = time.time() + _MTOOL_TTL
                _schedule_merge_debounce(client, key, msess)
                return

    # 2. Active /addsub or /addaudio collector
    mux = _MUX_SESSIONS.get(key)
    if not mux:
        return
    if time.time() > mux.get("expires", 0):
        _MUX_SESSIONS.pop(key, None)
        return

    mode = mux["mode"]
    if mode == "sub":
        if not message.document:
            return
        fname = (message.document.file_name or "").lower()
        if not fname.endswith(_SUB_EXTS):
            await message.reply_text(f"❌ {bsc('PLEASE SEND A .SRT, .ASS, OR .VTT SUBTITLE FILE.')}")
            return
    else:
        if not _is_audio_like(message):
            await message.reply_text(f"❌ {bsc('PLEASE SEND AN AUDIO FILE (.M4A, .AAC, .MP3, .OPUS, .AC3, .FLAC).')}")
            return

    _MUX_SESSIONS.pop(key, None)
    status = mux["panel_msg"]
    uid = message.from_user.id
    workdir = os.path.join(download_dir, f"mux_{mode}_{uid}_{int(time.time())}")
    out_dir = os.path.join(encode_dir, f"mux_{mode}_{uid}_{int(time.time())}")
    try:
        os.makedirs(workdir, exist_ok=True)
        os.makedirs(out_dir, exist_ok=True)
        vid_path = await _download_replied_media(client, mux["video_msg"], status, os.path.join(workdir, "v"))
        trk_path = await _download_replied_media(client, message, status, os.path.join(workdir, "t"))

        probe = await _probe_media(vid_path)
        streams = probe.get("streams") or []
        base = os.path.splitext(os.path.basename(vid_path))[0]
        out_path = os.path.join(out_dir, f"{base}_{'Subbed' if mode == 'sub' else 'DualAudio'}.mkv")

        lang = mux["lang"]
        if mode == "sub":
            existing_subs = sum(1 for s in streams if s.get("codec_type") == "subtitle")
            await status.edit_text(f"💬 {bsc(f'SOFT-MUXING {lang.upper()} SUBTITLE (LOSSLESS)...')}")
            cmd = [
                "ffmpeg", "-hide_banner", "-y",
                "-i", vid_path, "-i", trk_path,
                "-map", "0", "-map", "1:0",
                "-c", "copy",
                f"-metadata:s:s:{existing_subs}", f"language={lang}",
                out_path,
            ]
        else:
            existing_aud = sum(1 for s in streams if s.get("codec_type") == "audio")
            await status.edit_text(f"🎵 {bsc(f'MUXING {lang.upper()} AUDIO TRACK (LOSSLESS)...')}")
            cmd = [
                "ffmpeg", "-hide_banner", "-y",
                "-i", vid_path, "-i", trk_path,
                "-map", "0", "-map", "1:a:0",
                "-c", "copy",
                f"-metadata:s:a:{existing_aud}", f"language={lang}",
                out_path,
            ]

        rc, _, err = await _run_cmd(cmd, timeout=900)
        if rc != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
            raise RuntimeError(err[-400:] if err else f"FFmpeg {mode} mux failed.")

        await upload_to_tg(out_path, mux["origin_msg"], status)
        await _finish_upload_status(status, mux["origin_msg"], os.path.basename(out_path))
    except Exception as e:
        LOGGER.error(f"Mux ({mode}) error: {e}")
        await status.edit_text(f"❌ {bsc('MUX FAILED')}: <code>{html.escape(str(e)[:400])}</code>")
    finally:
        _cleanup_dir(workdir)
        _cleanup_dir(out_dir)
