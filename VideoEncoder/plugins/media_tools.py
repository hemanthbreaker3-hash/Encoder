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
import urllib.parse
import tarfile
import urllib.request
import zipfile

from pyrogram import Client, enums, filters
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

from .. import BOT_HANDLE, BOT_NAME, LOGGER, app, download_dir, encode_dir, memory_file
from ..utils.audio_lang import build_default_audio_lang_args, is_untagged_lang, normalize_iso_lang, probe_audio_langs_async
from ..utils.cmd_parser import build_task_opts, format_quality_label, parse_command_flags, parse_trim_ranges_from_str
from ..utils.trim_renamer import (
    _safe_answer_cb,
    apply_trim_clip_rename,
    handle_trim_rename_callback,
    handle_trim_rename_text,
    prompt_trim_ranges_input,
    prompt_trim_rename_before_upload,
    upload_trim_clips_concurrent,
)
from ..utils.database.access_db import db
from ..utils.database.add_user import AddUserToDatabase
from ..utils.display_progress import (
    TimeFormatter,
    _render_standalone_bar,
    humanbytes,
    progress_for_pyrogram,
)
from ..utils.encoding import encode as run_encode, get_duration, get_last_encode_error
from ..utils.direct_link_generator import direct_link_generator
from ..utils.helper import check_chat, handle_url
from ..utils.languages import _lookup_lang
from ..utils.task_tracker import clear_task, progress_buttons, render_live_progress_card, start_task, update_task
from ..utils.ui_style import bsc, btn, sc
from ..utils.uploads.telegram import _get_target_channels, upload_to_tg, upload_via_user_session
from ..utils.user_media_prefs import build_ffmpeg_metadata_args, get_user_thumb_path, resolve_user_metadata
from ..utils.tg_stream_proxy import TelegramStreamProxy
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
    "mov_text": "mks",
    "hdmv_pgs_subtitle": "sup",
    "dvd_subtitle": "mks",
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
    """Parse HH:MM:SS:ms, HH:MM:SS(.ms), MM:SS(.ms), or raw seconds into float seconds."""
    s = re.sub(r":+", ":", (raw or "").strip()).strip(":")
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
        if len(parts) == 4 and re.fullmatch(r"\d+", parts[3]):
            h, m, sec = float(parts[0]), float(parts[1]), float(parts[2])
            if h < 0 or m < 0 or sec < 0:
                raise ValueError("Negative timestamp")
            return h * 3600.0 + m * 60.0 + sec + float(f"0.{parts[3]}")
        raise ValueError(f"Invalid timestamp: {raw}")
    val = float(s)
    if val < 0:
        raise ValueError("Negative timestamp")
    return val


def _fmt_ts(seconds: float) -> str:
    total_ms = max(0, int(round(float(seconds) * 1000.0)))
    total_s, ms = divmod(total_ms, 1000)
    h, rem = divmod(total_s, 3600)
    m, s = divmod(rem, 60)
    if ms:
        return f"{h:02d}:{m:02d}:{s:02d}:{ms:03d}"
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


_REMOTE_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _http_ffmpeg_input_args(url: str) -> list:
    if not str(url).lower().startswith(("http://", "https://")):
        return []
    return [
        "-user_agent", _REMOTE_UA,
        "-reconnect", "1",
        "-reconnect_streamed", "1",
        "-reconnect_delay_max", "5",
        "-rw_timeout", "15000000",
    ]


def _scrape_url_metadata_sync(raw_url: str) -> tuple:
    """Resolve direct link + follow redirects & scrape Content-Disposition / Content-Length (zero full download)."""
    resolved = raw_url
    try:
        gen = direct_link_generator(raw_url)
        if gen:
            resolved = gen
    except Exception:
        pass

    final_url = resolved
    filename = ""
    content_len = 0
    try:
        req = urllib.request.Request(
            resolved,
            headers={"User-Agent": _REMOTE_UA, "Range": "bytes=0-0"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            final_url = resp.geturl() or resolved
            cd = resp.headers.get("Content-Disposition") or ""
            m_fn = re.search(r"""filename\*?=(?:UTF-8''|"?)([^";\r\n]+)""", cd, re.IGNORECASE)
            if m_fn:
                filename = urllib.parse.unquote(m_fn.group(1).strip().strip('"'))
            cr = resp.headers.get("Content-Range") or ""
            m_cr = re.search(r"/(\d+)$", cr)
            if m_cr:
                content_len = int(m_cr.group(1))
            elif resp.headers.get("Content-Length") and str(resp.headers.get("Content-Length")).isdigit():
                cl = int(resp.headers.get("Content-Length"))
                if cl > 1:
                    content_len = cl
    except Exception:
        pass

    if not filename:
        try:
            parsed_path = urllib.parse.urlparse(final_url).path
            filename = urllib.parse.unquote(os.path.basename(parsed_path)) or "Direct_Media.mkv"
        except Exception:
            filename = "Direct_Media.mkv"
    return final_url, filename, content_len


async def _resolve_remote_media_url(raw_url: str) -> tuple:
    return await asyncio.to_thread(_scrape_url_metadata_sync, raw_url)


def _pick_primary_video_map_from_probe(probe: dict) -> str:
    streams = probe.get("streams") or []
    image_codecs = {"mjpeg", "png", "bmp", "webp", "gif", "tiff"}
    fallback_idx = None
    for st in streams:
        if st.get("codec_type") != "video":
            continue
        idx = st.get("index")
        if idx is None:
            continue
        if fallback_idx is None:
            fallback_idx = idx
        disp = st.get("disposition") or {}
        cname = (st.get("codec_name") or "").lower()
        if disp.get("attached_pic") == 1 or cname in image_codecs:
            continue
        return f"0:{idx}"
    return f"0:{fallback_idx}" if fallback_idx is not None else "0:v:0"


async def _stream_tg_head_for_probe(client: Client, media_msg: Message, workdir: str, limit_mb: int = 8) -> tuple:
    """Stream ONLY the first ~8 MB of a Telegram file for instant zero-full-download MediaInfo probing."""
    os.makedirs(workdir, exist_ok=True)
    fname = _sanitize_filename(_media_display_name(media_msg), f"probe_{media_msg.id}.mkv")
    chunk_path = os.path.join(workdir, f"head_{fname}")

    true_size = 0
    true_dur = 0
    for attr in ("video", "document", "audio", "voice", "animation"):
        obj = getattr(media_msg, attr, None)
        if obj:
            true_size = int(getattr(obj, "file_size", 0) or 0)
            true_dur = int(getattr(obj, "duration", 0) or 0)
            break

    written = 0
    with open(chunk_path, "wb") as out_fp:
        async for chunk in client.stream_media(media_msg, limit=limit_mb):
            if not chunk:
                break
            out_fp.write(chunk)
            written += len(chunk)

    if written == 0 or not os.path.isfile(chunk_path):
        raise RuntimeError("Empty stream chunk.")
    return chunk_path, true_size, true_dur, fname


async def _probe_media(target: str) -> dict:
    extra = []
    if str(target).lower().startswith(("http://", "https://")):
        extra = [
            "-user_agent", _REMOTE_UA,
            "-rw_timeout", "15000000",
            "-analyzeduration", "5000000",
            "-probesize", "5000000",
        ]
    cmd = [
        "ffprobe",
        "-v", "quiet",
        *extra,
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


_ANY_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


def _extract_source_and_args(message: Message) -> tuple:
    """
    Universal media source resolver for all media tools.
    Returns (media_msg, url_arg, remaining_args_str).
    Supports:
      - Replied Telegram video/document/audio/animation
      - Attached Telegram video/document/audio/animation with caption command
      - Direct HTTP/HTTPS URL inside command text/caption
      - Replied text/caption message containing an HTTP/HTTPS URL
    """
    media_msg = _get_media_msg(message)
    raw = (message.text or message.caption or "").strip()
    parts = raw.split(None, 1)
    arg_str = parts[1].strip() if len(parts) > 1 else ""

    url_arg = None
    m = _ANY_URL_RE.search(arg_str)
    if m:
        url_arg = m.group(0).rstrip(".,;)\]>")
        arg_str = (arg_str[: m.start()] + " " + arg_str[m.end() :]).strip()
        arg_str = re.sub(r"\s+", " ", arg_str).strip()

    if not media_msg and not url_arg and message.reply_to_message:
        r_txt = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()
        rm = _ANY_URL_RE.search(r_txt)
        if rm:
            url_arg = rm.group(0).rstrip(".,;)\]>")

    return media_msg, url_arg, arg_str


async def _download_replied_media(client: Client, media_msg: Message, status_msg: Message, workdir: str) -> str:
    os.makedirs(workdir, exist_ok=True)
    fname = _sanitize_filename(_media_display_name(media_msg), f"media_{media_msg.id}.mkv")
    dest = os.path.join(workdir, fname)
    c_time = time.time()
    try:
        uc = await get_user_client()
        if uc is not None and getattr(media_msg, "chat", None) and getattr(media_msg, "id", None):
            u_msg = await uc.get_messages(media_msg.chat.id, media_msg.id)
            if u_msg and (u_msg.video or u_msg.document or u_msg.audio or u_msg.animation):
                u_path = await uc.download_media(
                    u_msg,
                    file_name=dest,
                    progress=progress_for_pyrogram,
                    progress_args=(f"📥 Downloading {fname} (User Session)", status_msg, c_time),
                )
                if u_path and os.path.isfile(u_path):
                    return u_path
    except Exception as u_err:
        LOGGER.warning(f"Media tool User Session download fallback to bot client: {u_err}")

    path = await client.download_media(
        media_msg,
        file_name=dest,
        progress=progress_for_pyrogram,
        progress_args=(f"📥 Downloading {fname}", status_msg, c_time),
    )
    if not path or not os.path.isfile(path):
        raise RuntimeError("Failed to download media from Telegram.")
    return path


async def _download_media_source(
    client: Client,
    media_msg: Message | None,
    url_arg: str | None,
    status_msg: Message,
    workdir: str,
) -> str:
    """Download either a direct URL (GDrive / direct_link_generator / aria2c) or a Telegram media/file."""
    os.makedirs(workdir, exist_ok=True)
    if url_arg:
        url = url_arg.strip()
        if "drive.google.com" in url:
            from ..utils.uploads.drive import _get_file_id
            from ..utils.uploads.drive.download import Downloader

            file_id = _get_file_id(url)
            dl_drive = Downloader()
            gname = _sanitize_filename(dl_drive.name(file_id) or f"gdrive_{int(time.time())}.mkv")
            await dl_drive.handle_drive(status_msg, url, gname, False)
            gpath = os.path.join(download_dir, gname)
            if os.path.isfile(gpath):
                dest = os.path.join(workdir, gname)
                shutil.move(gpath, dest)
                return dest
            raise RuntimeError("Google Drive download failed.")
        try:
            resolved = direct_link_generator(url)
            if resolved:
                url = resolved
        except Exception:
            pass
        dl_subdir = os.path.join(workdir, f"url_{int(time.time() * 1000)}")
        return await handle_url(url, dl_subdir, status_msg, auto_name=True)

    if media_msg:
        return await _download_replied_media(client, media_msg, status_msg, workdir)
    raise RuntimeError("No Telegram media/file or download link found.")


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
_TELEGRAPH_TOKEN = None


def _telegraph_post_sync(endpoint: str, payload: dict) -> dict:
    data_bytes = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegra.ph/{endpoint}",
        data=data_bytes,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (compatible; ALONEKINGSTAR-Bot/1.0)",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


async def _publish_mediainfo_telegraph(display_name: str, full_txt: str, cli_txt: str | None = None) -> str | None:
    """Publish full MediaInfo report to Telegraph (telegra.ph) and return the public URL."""
    global _TELEGRAPH_TOKEN
    try:
        if not _TELEGRAPH_TOKEN:
            acc = await asyncio.to_thread(
                _telegraph_post_sync,
                "createAccount",
                {
                    "short_name": BOT_NAME[:32],
                    "author_name": BOT_NAME,
                    "author_url": f"https://t.me/{BOT_HANDLE.lstrip('@')}",
                },
            )
            if acc.get("ok") and acc.get("result", {}).get("access_token"):
                _TELEGRAPH_TOKEN = acc["result"]["access_token"]
            else:
                return None

        body_text = (cli_txt or full_txt or "").strip()
        chunks = [body_text[i : i + 14000] for i in range(0, min(len(body_text), 56000), 14000)] or ["No MediaInfo data."]
        nodes = [
            {"tag": "h4", "children": [f"🎬 {display_name[:120]}"]},
            {"tag": "p", "children": [f"Generated by {BOT_NAME} ({BOT_HANDLE})"]},
        ]
        for ch in chunks:
            nodes.append({"tag": "pre", "children": [ch]})

        page = await asyncio.to_thread(
            _telegraph_post_sync,
            "createPage",
            {
                "access_token": _TELEGRAPH_TOKEN,
                "title": f"MediaInfo • {display_name[:80]}",
                "author_name": BOT_NAME,
                "author_url": f"https://t.me/{BOT_HANDLE.lstrip('@')}",
                "content": nodes,
                "return_content": False,
            },
        )
        if page.get("ok") and page.get("result", {}).get("url"):
            return page["result"]["url"]
    except Exception as te:
        LOGGER.warning(f"Telegraph MediaInfo publish failed: {te}")
    return None


async def _run_mediainfo_cli(target: str) -> str | None:
    """Run native `mediainfo` CLI if installed for rich standard technical output."""
    if not shutil.which("mediainfo"):
        return None
    try:
        rc, out, _ = await _run_cmd(["mediainfo", target], timeout=60)
        if rc == 0 and out.strip():
            return out.strip()
    except Exception:
        pass
    return None


# 1. /mediainfo (or /mi) — Full Technical MediaInfo Inspector
# =====================================================================
@app.on_message(filters.command(["mediainfo", "mi"]))
async def mediainfo_command(client: Client, message: Message):
    if not await check_chat(message, chat="Both"):
        return
    await AddUserToDatabase(client, message)
    _cleanup_expired_sessions()

    media_msg, url_arg, _ = _extract_source_and_args(message)

    if not url_arg and not media_msg:
        await message.reply_text(
            f"╭── {bsc('🔎 MEDIAINFO INSPECTOR')}\n"
            f"│ {sc('Reply to any video, audio, or document with')} <code>/mediainfo</code>\n"
            f"│ {sc('Or pass a direct URL')}: <code>/mediainfo https://...</code>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    uid = message.from_user.id if message.from_user else message.chat.id
    status = await message.reply_text(f"🔎 {bsc('INSPECTING MEDIA STREAMS...')}")
    workdir = os.path.join(download_dir, f"mi_{uid}_{int(time.time())}")
    try:
        if url_arg:
            await status.edit_text(f"🔎 {bsc('SCRAPING & PROBING REMOTE URL (ZERO DOWNLOAD)...')}")
            probe_url, scraped_name, scraped_size = await _resolve_remote_media_url(url_arg)
            display_name = scraped_name or (probe_url.split("/")[-1].split("?")[0] or "Direct URL")
            probe = await _probe_media(probe_url)
            if scraped_size and not int((probe.get("format") or {}).get("size") or 0):
                probe.setdefault("format", {})["size"] = str(scraped_size)
            cli_txt = await _run_mediainfo_cli(probe_url)
        else:
            await status.edit_text(f"🔎 {bsc('STREAM-PROBING TELEGRAM MEDIA (ZERO DOWNLOAD)...')}")
            async with TelegramStreamProxy(client, media_msg) as proxy:
                display_name = proxy.file_name
                probe = await _probe_media(proxy.url)
                fmt = probe.setdefault("format", {})
                if proxy.file_size:
                    fmt["size"] = str(proxy.file_size)
                if proxy.duration and not float(fmt.get("duration") or 0):
                    fmt["duration"] = str(proxy.duration)
                cli_txt = await _run_mediainfo_cli(proxy.url)

        card_html, full_txt = _format_mediainfo_card(probe, display_name)
        report_txt = cli_txt or full_txt

        tg_url = await _publish_mediainfo_telegraph(display_name, full_txt, cli_txt=cli_txt)

        token = secrets.token_hex(6)
        _MTOOL_SESSIONS[token] = {
            "type": "mediainfo",
            "uid": uid,
            "name": _sanitize_filename(os.path.splitext(display_name)[0], "mediainfo") + "_mediainfo.txt",
            "txt": report_txt,
            "expires": time.time() + _MTOOL_TTL,
        }

        if tg_url:
            card_html = card_html.replace(
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
                f"│\n│ 🌐 {bsc('TELEGRAPH')}: <a href='{tg_url}'>{sc('Open Full MediaInfo Report')}</a>\n"
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
            )
            kb = InlineKeyboardMarkup([
                [btn("🌐 View Full MediaInfo (Telegraph)", url=tg_url, style="success")],
                [
                    btn("📄 Download .txt", callback_data=f"mtool:mitxt:{token}", style="primary"),
                    btn("✖️ Close", callback_data=f"mtool:close:{token}", style="danger"),
                ],
            ])
        else:
            kb = InlineKeyboardMarkup([
                [
                    btn("📄 Full Report (.txt)", callback_data=f"mtool:mitxt:{token}", style="primary"),
                    btn("✖️ Close", callback_data=f"mtool:close:{token}", style="danger"),
                ]
            ])
        await status.edit_text(card_html, reply_markup=kb, disable_web_page_preview=False if tg_url else True)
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

    media_msg, url_arg, arg_str = _extract_source_and_args(message)

    if not media_msg and not url_arg:
        await message.reply_text(
            f"╭── {bsc('✂️ LOSSLESS VIDEO TRIMMER (SINGLE, MULTI & MILLISECONDS)')}\n"
            f"│ {sc('Reply to any video/file or pass a direct link with 1 or unlimited ranges (or no args for interactive input):')}\n"
            f"│ ▸ {sc('Interactive')}: <code>/trim</code> ({sc('reply to video')})\n"
            f"│ ▸ {sc('Single')}: <code>/trim 00:01:20 00:03:45</code>\n"
            f"│ ▸ {sc('Milliseconds')}: <code>/trim 00:01:20:500-00:03:45:250</code>\n"
            f"│ ▸ {sc('Multi-Clip')}: <code>/trim 00:01:00:000-00:02:00:500,00:05:00:250-00:06:30:750</code>\n"
            f"│ ▸ {sc('Direct Link')}: <code>/trim https://link/video.mkv 00:01:20:500-00:03:45:000</code>\n"
            f"│ ▸ {sc('Before upload, bot shows numbered clip list (1., 2., ...) to rename with extension')}\n"
            f"│ ▸ {sc('Zero re-encoding • Preserves all audio & subtitle tracks')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    # Optional -n CustomName / -doc / -vid (can appear before or after timestamps)
    custom_name = None
    force_doc = False
    force_vid = False
    if re.search(r"(?:^|\s)--?doc\b", arg_str, re.IGNORECASE):
        force_doc = True
        arg_str = re.sub(r"(?:^|\s)--?doc\b", " ", arg_str, flags=re.IGNORECASE).strip()
    if re.search(r"(?:^|\s)--?(?:vid|video)\b", arg_str, re.IGNORECASE):
        force_vid = True
        arg_str = re.sub(r"(?:^|\s)--?(?:vid|video)\b", " ", arg_str, flags=re.IGNORECASE).strip()
    name_match = re.search(
        r"(?:^|\s)(?:-n|--name)\s+(.+?)(?=\s+(?:\d{1,2}:\d{2}|-(?:doc|vid|video|trim|cut)\b)|$)",
        arg_str,
        re.IGNORECASE,
    )
    if name_match:
        custom_name = name_match.group(1).strip().strip('"').strip("'")
        arg_str = (arg_str[:name_match.start()] + " " + arg_str[name_match.end():]).strip()

    trim_ranges = parse_trim_ranges_from_str(arg_str) if arg_str else []
    if arg_str and not trim_ranges:
        await message.reply_text(
            f"❌ {bsc('INVALID TIMESTAMPS')}\n"
            f"▸ {sc('Single')}: <code>/trim 00:01:00-00:02:30</code> {sc('or')} <code>/trim 00:01:00:500-00:02:30:250</code>\n"
            f"▸ {sc('Multiple')}: <code>/trim 00:01:00:000-00:02:00:500,00:05:00:250-00:06:30:000</code>"
        )
        return

    if not trim_ranges:
        init_name = _media_display_name(media_msg) if media_msg else _url_short_label(url_arg or "")
        init_dur = (
            getattr(media_msg.video, "duration", None)
            if (media_msg and getattr(media_msg, "video", None))
            else None
        )
        status = await message.reply_text(f"✂️ {bsc('OPENING INTERACTIVE TRIM MENU...')}")
        trim_ranges, status = await prompt_trim_ranges_input(
            status,
            message,
            media_name=init_name,
            duration=init_dur,
        )
        if not trim_ranges:
            return
        total_clips = len(trim_ranges)
        hdr_lbl = f"PREPARING {total_clips} LOSSLESS CLIPS..." if total_clips > 1 else f"PREPARING LOSSLESS TRIM ({_fmt_ts(trim_ranges[0][0])} → {_fmt_ts(trim_ranges[0][1]) if trim_ranges[0][1] is not None else 'END'})..."
        try:
            await status.edit_text(f"✂️ {bsc(hdr_lbl)}")
        except Exception:
            pass
    else:
        total_clips = len(trim_ranges)
        hdr_lbl = f"PREPARING {total_clips} LOSSLESS CLIPS..." if total_clips > 1 else f"PREPARING LOSSLESS TRIM ({_fmt_ts(trim_ranges[0][0])} → {_fmt_ts(trim_ranges[0][1]) if trim_ranges[0][1] is not None else 'END'})..."
        status = await message.reply_text(f"✂️ {bsc(hdr_lbl)}")
    workdir = os.path.join(download_dir, f"trim_{message.from_user.id}_{int(time.time())}")
    out_dir = os.path.join(encode_dir, f"trim_{message.from_user.id}_{int(time.time())}")
    try:
        os.makedirs(out_dir, exist_ok=True)
        # Always download fully before trimming for 100% lossless keyframe & multi-track accuracy
        from ..utils.encoding import _pick_primary_video_map
        in_path = await _download_media_source(client, media_msg, url_arg, status, workdir)
        base, ext = os.path.splitext(os.path.basename(in_path))
        ext = ext or ".mkv"
        v_map = _pick_primary_video_map(in_path)
        trim_uid = message.from_user.id if getattr(message, "from_user", None) else message.chat.id
        def_alang = await db.get_default_audio_lang(trim_uid)
        trim_alang_args = build_default_audio_lang_args(in_path, def_alang, probed_langs=(await probe_audio_langs_async(in_path)) if def_alang else None)
        trim_meta_tag = await resolve_user_metadata(trim_uid, no_meta=bool(parsed_trim.get("no_meta")))

        ok_count = 0
        fail_count = 0
        last_name = os.path.basename(in_path)
        produced_clips = []

        # Step 1: Trim up to 3 clips SIMULTANEOUSLY in parallel while preserving exact 1..N order
        trim_sem = asyncio.Semaphore(3)
        trim_slots = [None] * total_clips
        cut_done = 0
        cut_err_first = None

        async def _cut_one_clip(idx: int, start_s: float, end_s):
            nonlocal cut_done, fail_count, cut_err_first
            async with trim_sem:
                end_lbl = _fmt_ts(end_s) if end_s is not None else "END"
                if custom_name:
                    c_stem, c_ext = os.path.splitext(_sanitize_filename(custom_name, f"{base}_trim{ext}"))
                    c_ext = c_ext or ext
                    out_name = f"{c_stem}{c_ext}"
                else:
                    out_name = f"{base}_[Clip_{idx}]{ext}" if total_clips > 1 else f"{base}_trim{ext}"
                clip_sub = os.path.join(out_dir, f"c{idx:03d}")
                os.makedirs(clip_sub, exist_ok=True)
                out_path = os.path.join(clip_sub, out_name)

                cmd = [
                    "ffmpeg", "-hide_banner", "-y",
                    "-ss", f"{start_s:.3f}",
                    "-i", in_path,
                ]
                if end_s is not None and end_s > start_s:
                    cmd.extend(["-t", f"{max(0.05, end_s - start_s):.3f}"])
                clip_meta_args = build_ffmpeg_metadata_args(
                    trim_meta_tag,
                    include_video=True,
                    include_audio=True,
                    include_subs=True,
                    is_mp4=out_path.lower().endswith((".mp4", ".mov", ".m4v")),
                )
                cmd.extend([
                    "-map", v_map, "-map", "0:a?", "-map", "0:s?",
                    "-c", "copy",
                    "-max_interleave_delta", "0",
                    "-avoid_negative_ts", "make_zero",
                    "-ignore_unknown",
                    *trim_alang_args,
                    *clip_meta_args,
                    out_path,
                ])
                rc, _, err = await _run_cmd(cmd, timeout=900)
                if rc != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
                    fail_count += 1
                    if not cut_err_first:
                        cut_err_first = err[-400:] if err else "FFmpeg trim failed."
                    LOGGER.warning(f"Trim clip {idx}/{total_clips} failed: {err[-200:] if err else rc}")
                    return
                trim_slots[idx - 1] = {
                    "idx": idx,
                    "path": out_path,
                    "name": out_name,
                    "default_name": out_name,
                    "range_lbl": f"{_fmt_ts(start_s)} → {end_lbl}",
                    "size": os.path.getsize(out_path),
                }
                cut_done += 1
                try:
                    par_n = min(3, total_clips)
                    await status.edit_text(
                        f"✂️ {bsc(f'TRIMMING {par_n} CLIPS IN PARALLEL ({cut_done}/{total_clips} READY)...')}"
                    )
                except Exception:
                    pass

        try:
            par_n = min(3, total_clips)
            await status.edit_text(
                f"✂️ {bsc(f'TRIMMING {par_n} CLIPS SIMULTANEOUSLY (0/{total_clips})...')}"
            )
        except Exception:
            pass

        await asyncio.gather(*[
            asyncio.create_task(_cut_one_clip(idx, s_s, e_s))
            for idx, (s_s, e_s) in enumerate(trim_ranges, start=1)
        ])
        produced_clips = [c for c in trim_slots if c is not None]
        if total_clips == 1 and not produced_clips:
            raise RuntimeError(cut_err_first or "FFmpeg trim failed.")

        # Free downloaded source once all clips are cut
        _cleanup_dir(workdir)

        if not produced_clips:
            raise RuntimeError("No clips could be trimmed from the provided timestamps.")

        # Step 2: Show numbered trimmed list & let user rename any/all clips (with optional extension) before upload
        panel_ref = {"msg": status}
        confirmed_clips = await prompt_trim_rename_before_upload(
            status, message, produced_clips, panel_ref=panel_ref
        )
        status = panel_ref.get("msg") or status
        if confirmed_clips is None:
            try:
                await status.edit_text(f"✖️ {bsc(f'{BOT_NAME} • TRIM UPLOAD CANCELLED.')}")
            except Exception:
                pass
            return

        # Step 3: Upload 3 trimmed clips simultaneously at max MTProto speed
        async def _upload_one_trim_clip(seq_i, cl, final_clip_path, prog_cb):
            return await upload_to_tg(
                final_clip_path,
                message,
                status,
                force_video=force_vid,
                force_doc=force_doc,
                progress_callback=prog_cb,
                silent_status=True,
            )

        batch_results = await upload_trim_clips_concurrent(
            confirmed_clips,
            status,
            _upload_one_trim_clip,
            concurrency=3,
        )
        for _seq_i, _cl, _fname, _link, _err in batch_results:
            if _err is None:
                ok_count += 1
                last_name = _fname
            else:
                fail_count += 1

        selected_total = len(confirmed_clips)
        if selected_total == 1 and ok_count == 1:
            await _finish_upload_status(status, message, last_name)
        else:
            await status.edit_text(
                f"╭── {bsc(f'✅ {BOT_NAME} • MULTI-TRIM COMPLETE!')}\n"
                f"│ ▸ {sc('Uploaded')}: <code>{ok_count}/{selected_total}</code> {sc('clips to your DM')}"
                + (f" • <code>{fail_count}</code> {sc('failed')}" if fail_count else "") + "\n"
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
            )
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

    media_msg, url_arg, arg_str = _extract_source_and_args(message)
    if not media_msg and not url_arg:
        await message.reply_text(
            f"╭── {bsc('🎞 VIDEO SAMPLE GENERATOR')}\n"
            f"│ {sc('Reply to any video/file or pass a direct link:')}\n"
            f"│ ▸ <code>/sample</code> — {sc('30s preview clip (auto-skips intro)')}\n"
            f"│ ▸ <code>/sample 45</code> — {sc('Custom duration (5–180s)')}\n"
            f"│ ▸ <code>/sample https://link/video.mkv 30 00:05:00</code>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    parts = arg_str.split()
    sample_sec = 30
    custom_start = None
    if len(parts) >= 1:
        try:
            sample_sec = max(5, min(180, int(float(parts[0]))))
        except ValueError:
            await message.reply_text(f"❌ {bsc('INVALID DURATION')}: <code>/sample 30</code>")
            return
    if len(parts) >= 2:
        try:
            custom_start = _parse_timestamp(parts[1])
        except ValueError as e:
            await message.reply_text(f"❌ {bsc('INVALID START TIME')}: <code>{html.escape(str(e))}</code>")
            return

    status = await message.reply_text(f"🎞 {bsc(f'GENERATING {sample_sec}S SAMPLE CLIP...')}")
    workdir = os.path.join(download_dir, f"sample_{message.from_user.id}_{int(time.time())}")
    out_dir = os.path.join(encode_dir, f"sample_{message.from_user.id}_{int(time.time())}")
    try:
        os.makedirs(out_dir, exist_ok=True)
        out_path = None

        sample_uid = message.from_user.id if getattr(message, "from_user", None) else message.chat.id
        sample_meta_tag = await resolve_user_metadata(sample_uid)

        async def _cut_sample_from_source(src_input: str, base_name: str, src_ext: str, v_map: str, start_s: float, is_remote: bool):
            http_args = _http_ffmpeg_input_args(src_input) if is_remote else []
            mp4_path = os.path.join(out_dir, f"{base_name}_Sample_{sample_sec}s.mp4")
            mp4_meta_args = build_ffmpeg_metadata_args(sample_meta_tag, include_subs=False, is_mp4=True)
            cmd_mp4 = [
                "ffmpeg", "-hide_banner", "-y",
                *http_args,
                "-ss", f"{start_s:.3f}",
                "-t", str(sample_sec),
                "-i", src_input,
                "-map", v_map, "-map", "0:a?",
                "-c", "copy",
                "-movflags", "+faststart",
                "-max_interleave_delta", "0",
                "-avoid_negative_ts", "make_zero",
                "-ignore_unknown",
                *mp4_meta_args,
                mp4_path,
            ]
            rc1, _, err1 = await _run_cmd(cmd_mp4, timeout=600)
            if rc1 == 0 and os.path.isfile(mp4_path) and os.path.getsize(mp4_path) > 0:
                return mp4_path, ""
            if os.path.isfile(mp4_path):
                try:
                    os.remove(mp4_path)
                except OSError:
                    pass
            fb_ext = src_ext if src_ext and src_ext.lower() in (".mkv", ".mp4", ".mov", ".webm") else ".mkv"
            mkv_path = os.path.join(out_dir, f"{base_name}_Sample_{sample_sec}s{fb_ext}")
            mkv_meta_args = build_ffmpeg_metadata_args(
                sample_meta_tag,
                is_mp4=fb_ext.lower() in (".mp4", ".mov", ".m4v"),
            )
            cmd_mkv = [
                "ffmpeg", "-hide_banner", "-y",
                *http_args,
                "-ss", f"{start_s:.3f}",
                "-t", str(sample_sec),
                "-i", src_input,
                "-map", v_map, "-map", "0:a?", "-map", "0:s?",
                "-c", "copy",
                "-max_interleave_delta", "0",
                "-avoid_negative_ts", "make_zero",
                "-ignore_unknown",
                *mkv_meta_args,
                mkv_path,
            ]
            rc2, _, err2 = await _run_cmd(cmd_mkv, timeout=600)
            if rc2 == 0 and os.path.isfile(mkv_path) and os.path.getsize(mkv_path) > 0:
                return mkv_path, ""
            return None, (err2 or err1)

        # STRICTLY ZERO-DOWNLOAD sample extraction (NO full-download fallback)
        if url_arg and not media_msg:
            await status.edit_text(f"🎞 {bsc(f'REMOTE-PROBING & EXTRACTING {sample_sec}S SAMPLE (ZERO DOWNLOAD)...')}")
            remote_url, scraped_name, _ = await _resolve_remote_media_url(url_arg)
            r_probe = await _probe_media(remote_url)
            total_dur = float((r_probe.get("format") or {}).get("duration") or 0)
            start_s = custom_start if custom_start is not None else (int(total_dur * 0.25) if total_dur > sample_sec * 2 else 0)
            base, ext = os.path.splitext(_sanitize_filename(scraped_name, "Sample.mkv"))
            v_map = _pick_primary_video_map_from_probe(r_probe)
            await status.edit_text(f"🎞 {bsc(f'STREAM-EXTRACTING {sample_sec}S SAMPLE FROM {_fmt_ts(start_s)}...')}")
            out_path, err = await _cut_sample_from_source(remote_url, base, ext, v_map, start_s, is_remote=True)
            if not out_path:
                raise RuntimeError(
                    "Zero-download remote sample extraction failed (download fallback is strictly disabled). "
                    + (err[-300:] if err else "")
                )
        else:
            await status.edit_text(f"🎞 {bsc(f'MTPROTO STREAM-PROBING TELEGRAM MEDIA (ZERO DOWNLOAD)...')}")
            async with TelegramStreamProxy(client, media_msg) as proxy:
                r_probe = await _probe_media(proxy.url)
                total_dur = float((r_probe.get("format") or {}).get("duration") or proxy.duration or 0)
                start_s = custom_start if custom_start is not None else (int(total_dur * 0.25) if total_dur > sample_sec * 2 else 0)
                base, ext = os.path.splitext(_sanitize_filename(proxy.file_name, "Sample.mkv"))
                v_map = _pick_primary_video_map_from_probe(r_probe)
                await status.edit_text(f"🎞 {bsc(f'STREAM-EXTRACTING {sample_sec}S SAMPLE FROM {_fmt_ts(start_s)} (ZERO DOWNLOAD)...')}")
                out_path, err = await _cut_sample_from_source(proxy.url, base, ext, v_map, start_s, is_remote=True)
                if not out_path:
                    raise RuntimeError(
                        "Zero-download Telegram stream sample failed (download fallback is strictly disabled). "
                        + (err[-300:] if err else "")
                    )

        sample_def_lang = normalize_iso_lang(await db.get_default_audio_lang(message.from_user.id))
        if sample_def_lang and out_path and os.path.isfile(out_path):
            s_alang_args = build_default_audio_lang_args(
                out_path,
                sample_def_lang,
                probed_langs=await probe_audio_langs_async(out_path),
            )
            if s_alang_args:
                s_tmp = os.path.join(out_dir, f"tagged_{os.path.basename(out_path)}")
                s_cmd = ["ffmpeg", "-hide_banner", "-y", "-i", out_path, "-map", "0", "-c", "copy", *s_alang_args]
                if out_path.lower().endswith((".mp4", ".mov", ".m4v")):
                    s_cmd += ["-movflags", "+faststart"]
                s_cmd.append(s_tmp)
                rc_s, _, _ = await _run_cmd(s_cmd, timeout=180)
                if rc_s == 0 and os.path.isfile(s_tmp) and os.path.getsize(s_tmp) > 0:
                    shutil.move(s_tmp, out_path)
                elif os.path.isfile(s_tmp):
                    try:
                        os.remove(s_tmp)
                    except OSError:
                        pass

        # Strictly upload /sample as playable Telegram Video Media (NEVER Document/File)
        await upload_to_tg(out_path, message, status, force_video=True)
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

    media_msg, url_arg, arg_str = _extract_source_and_args(message)
    if not media_msg and not url_arg:
        await message.reply_text(
            f"╭── {bsc('📸 VIDEO SCREENSHOTS & CONTACT SHEET')}\n"
            f"│ {sc('Reply to any video/file or pass a direct link:')}\n"
            f"│ ▸ <code>/ss</code> — {sc('6 evenly-spaced HD screenshots (album)')}\n"
            f"│ ▸ <code>/ss 8</code> — {sc('Custom count (2–10 screenshots)')}\n"
            f"│ ▸ <code>/ss https://link/video.mkv grid</code> — {sc('3x3 tiled contact-sheet collage')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    parts = arg_str.split()
    grid_mode = False
    count = 6
    if len(parts) >= 1:
        arg = parts[0].strip().lower()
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
        os.makedirs(workdir, exist_ok=True)
        in_source = None
        is_remote = False
        dur = 0.0
        base = "video"

        async def _extract_ss_from_stream(stream_url: str, display_base: str, fallback_dur: float = 0.0):
            r_probe = await _probe_media(stream_url)
            r_dur = float((r_probe.get("format") or {}).get("duration") or fallback_dur or 0)
            if r_dur <= 0:
                raise RuntimeError("Could not detect video duration via zero-download stream probe.")
            h_args = _http_ffmpeg_input_args(stream_url)
            num_frames = 9 if grid_mode else count
            step = r_dur / (num_frames + 1)
            grabbed = []
            for i in range(1, num_frames + 1):
                ts = step * i
                out_img = os.path.join(workdir, f"shot_{i:02d}.jpg")
                cmd_f = [
                    "ffmpeg", "-hide_banner", "-y",
                    *h_args,
                    "-ss", f"{ts:.3f}",
                    "-i", stream_url,
                    "-frames:v", "1",
                    "-q:v", "2",
                    out_img,
                ]
                rc_f, _, _ = await _run_cmd(cmd_f, timeout=90)
                if rc_f == 0 and os.path.isfile(out_img) and os.path.getsize(out_img) > 0:
                    grabbed.append((out_img, _fmt_ts(ts)))
            return r_dur, display_base, grabbed

        # STRICTLY ZERO-DOWNLOAD screenshot extraction (NO full-download fallback)
        if url_arg and not media_msg:
            await status.edit_text(f"📸 {bsc('REMOTE-PROBING & CAPTURING SCREENSHOTS (ZERO DOWNLOAD)...')}")
            remote_url, scraped_name, _ = await _resolve_remote_media_url(url_arg)
            dur, base, grabbed_frames = await _extract_ss_from_stream(remote_url, scraped_name or "Direct_URL")
        else:
            await status.edit_text(f"📸 {bsc('MTPROTO STREAM-CAPTURING SCREENSHOTS (ZERO DOWNLOAD)...')}")
            async with TelegramStreamProxy(client, media_msg) as proxy:
                dur, base, grabbed_frames = await _extract_ss_from_stream(proxy.url, proxy.file_name, fallback_dur=proxy.duration)

        if grid_mode:
            sheet_path = os.path.join(workdir, "contact_sheet.jpg")
            if not grabbed_frames:
                raise RuntimeError("Zero-download contact sheet generation failed (download fallback is disabled).")
            inp_args = []
            for fp, _ in grabbed_frames[:9]:
                inp_args.extend(["-i", fp])
            concat_n = len(grabbed_frames[:9])
            filt = "".join(f"[{i}:v]scale=480:-2[v{i}];" for i in range(concat_n))
            filt += "".join(f"[v{i}]" for i in range(concat_n)) + f"concat=n={concat_n}:v=1:a=0,tile=3x3:padding=6:margin=6:color=black"
            cmd_tile = ["ffmpeg", "-hide_banner", "-y", *inp_args, "-filter_complex", filt, "-frames:v", "1", "-q:v", "2", sheet_path]
            rc, _, err = await _run_cmd(cmd_tile, timeout=180)
            if rc != 0 or not os.path.isfile(sheet_path):
                raise RuntimeError(err[-400:] if err else "Contact sheet generation failed.")
            sheet_cap = (
                f"╭── {bsc(f'📸 {BOT_NAME} • 3X3 CONTACT SHEET')}\n"
                f"│ ▸ {sc('File')}: <code>{html.escape(base[:70])}</code>\n"
                f"│ ▸ {sc('Duration')}: <code>{_fmt_ts(dur)}</code>\n"
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
            )
            dm_cid = message.from_user.id if message.from_user else message.chat.id
            is_grp = bool(message.from_user and message.chat and message.chat.id != dm_cid)
            if is_grp:
                try:
                    await client.send_photo(chat_id=dm_cid, photo=sheet_path, caption=sheet_cap)
                except Exception:
                    await message.reply_photo(photo=sheet_path, caption=sheet_cap)
            else:
                await message.reply_photo(photo=sheet_path, caption=sheet_cap)
        else:
            shots = grabbed_frames
            if not shots:
                raise RuntimeError("No screenshots could be extracted via zero-download stream (download fallback is disabled).")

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
    selected = sess.setdefault("selected", set())
    total_tracks = len(ordered)
    total_pages = max(1, (total_tracks + _EXTRACT_PAGE_SIZE - 1) // _EXTRACT_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    sess["page"] = page
    chunk = ordered[page * _EXTRACT_PAGE_SIZE : (page + 1) * _EXTRACT_PAGE_SIZE]

    rows = []
    for tid in chunk:
        t = sess["tracks"][tid]
        is_sel = tid in selected
        mark = "✅" if is_sel else "⬜"
        style = "success" if is_sel else "primary"
        rows.append([btn(f"{mark} {t['label']}", callback_data=f"mtool:ext:{token}:{tid}", style=style)])

    if total_pages > 1:
        nav = []
        if page > 0:
            nav.append(btn("⬅️ Prev", callback_data=f"mtool:extpage:{token}:{page - 1}", style="primary"))
        nav.append(btn(f"📄 {page + 1}/{total_pages}", callback_data="mtool:noop:0"))
        if page + 1 < total_pages:
            nav.append(btn("Next ➡️", callback_data=f"mtool:extpage:{token}:{page + 1}", style="primary"))
        rows.append(nav)

    # Quick multi-select controls
    sel_count = len(selected)
    all_selected = total_tracks > 0 and sel_count >= total_tracks
    quick_row = []
    if all_selected:
        quick_row.append(btn("⬜ Deselect All", callback_data=f"mtool:extclr:{token}", style="danger"))
    else:
        quick_row.append(btn(f"✅ Select All ({total_tracks})", callback_data=f"mtool:extselall:{token}", style="primary"))
    if sess.get("audio_count", 0) > 0 and sess.get("sub_count", 0) > 0:
        rows.append(quick_row)
        rows.append([
            btn(f"🎵 All Audio ({sess['audio_count']})", callback_data=f"mtool:extselaud:{token}", style="primary"),
            btn(f"💬 All Subs ({sess['sub_count']})", callback_data=f"mtool:extselsub:{token}", style="primary"),
        ])
    else:
        rows.append(quick_row)

    done_lbl = f"🚀 Done — Extract Selected ({sel_count})" if sel_count > 0 else "🚀 Done — Select Tracks First"
    rows.append([btn(done_lbl, callback_data=f"mtool:extdone:{token}", style="success")])
    rows.append([btn("✖️ Close & Clean", callback_data=f"mtool:close:{token}", style="danger")])

    page_lbl = f" • {sc('Page')} <code>{page + 1}/{total_pages}</code>" if total_pages > 1 else ""
    text = (
        f"╭── {bsc(f'🎛 {BOT_NAME} • TRACK EXTRACTOR')}\n"
        f"│ ▸ {sc('File')}: <code>{html.escape(os.path.basename(sess['file'])[:65])}</code>\n"
        f"│ ▸ {sc('Audio Tracks')}: <code>{sess.get('audio_count', 0)}</code>  •  {sc('Subtitles')}: <code>{sess.get('sub_count', 0)}</code>{page_lbl}\n"
        f"│ ▸ {sc('Selected')}: <code>{sel_count}/{total_tracks}</code>  •  {sc('Mode')}: <code>100% Lossless Copy (Zero Encode)</code>\n"
        f"│ {sc('Select tracks (or tap Select All), then click Done to start extracting.')}\n"
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
    )
    return text, InlineKeyboardMarkup(rows)


@app.on_message(filters.command("extract"))
async def extract_command(client: Client, message: Message):
    if not await check_chat(message, chat="Both"):
        return
    await AddUserToDatabase(client, message)
    _cleanup_expired_sessions()

    media_msg, url_arg, _ = _extract_source_and_args(message)
    if not media_msg and not url_arg:
        await message.reply_text(
            f"╭── {bsc('🎛 AUDIO & SUBTITLE EXTRACTOR')}\n"
            f"│ {sc('Reply to any video/file or pass a direct link with')} <code>/extract</code>\n"
            f"│ ▸ <code>/extract https://link/video.mkv</code>\n"
            f"│ {sc('Select tracks (or Select All), then tap Done — 100% lossless copy, zero encode.')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    status = await message.reply_text(f"🎛 {bsc('SCANNING AUDIO & SUBTITLE TRACKS...')}")
    ext_uid = message.from_user.id if message.from_user else message.chat.id
    workdir = os.path.join(download_dir, f"ext_{ext_uid}_{int(time.time())}")
    try:
        in_path = await _download_media_source(client, media_msg, url_arg, status, workdir)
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
            "uid": ext_uid,
            "origin_msg": message,
            "file": in_path,
            "workdir": workdir,
            "tracks": tracks,
            "ordered_tids": ordered_tids,
            "selected": set(),
            "page": 0,
            "running": False,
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

    media_msg, url_arg, new_name_raw = _extract_source_and_args(message)
    new_name_raw = re.sub(r"^\s*-n\s+", "", new_name_raw).strip().strip('"').strip("'")

    if (not media_msg and not url_arg) or not new_name_raw:
        await message.reply_text(
            f"╭── {bsc('🏷 LOSSLESS RENAME & REMUX')}\n"
            f"│ {sc('Reply to any video/file or pass a direct link with:')}\n"
            f"│ ▸ <code>/rename My New Movie 1080p.mkv</code>\n"
            f"│ ▸ <code>/rename https://link/video.mkv My New Movie.mkv</code>\n"
            f"│ ▸ {sc('Zero re-encoding • Applies your thumbnail, caption & metadata')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    status = await message.reply_text(f"🏷 {bsc('PREPARING LOSSLESS RENAME & REMUX...')}")
    workdir = os.path.join(download_dir, f"ren_{message.from_user.id}_{int(time.time())}")
    out_dir = os.path.join(encode_dir, f"ren_{message.from_user.id}_{int(time.time())}")
    try:
        os.makedirs(out_dir, exist_ok=True)
        in_path = await _download_media_source(client, media_msg, url_arg, status, workdir)
        _, in_ext = os.path.splitext(in_path)
        in_ext = in_ext or ".mkv"

        out_name = _sanitize_filename(new_name_raw, os.path.basename(in_path))
        if not os.path.splitext(out_name)[1]:
            out_name += in_ext
        out_path = os.path.join(out_dir, out_name)

        uid = message.from_user.id if getattr(message, "from_user", None) else message.chat.id
        meta_tag = await resolve_user_metadata(uid)
        is_mp4_out = out_path.lower().endswith((".mp4", ".mov", ".m4v"))

        await status.edit_text(f"🏷 {bsc('REMUXING TO')} <code>{html.escape(out_name[:60])}</code>...")
        def_alang = await db.get_default_audio_lang(uid)
        ren_alang_args = build_default_audio_lang_args(in_path, def_alang, probed_langs=(await probe_audio_langs_async(in_path)) if def_alang else None)
        ren_meta_args = build_ffmpeg_metadata_args(meta_tag, is_mp4=is_mp4_out)
        cmd = ["ffmpeg", "-hide_banner", "-y", "-i", in_path, "-map", "0:v:0?", "-map", "0:a?", "-map", "0:s?", "-c", "copy", "-max_interleave_delta", "0", "-ignore_unknown", *ren_alang_args, *ren_meta_args]
        if is_mp4_out:
            cmd += ["-movflags", "+faststart"]
        cmd.append(out_path)

        rc, _, err = await _run_cmd(cmd, timeout=900)
        if (rc != 0 or not os.path.isfile(out_path) or os.path.getsize(out_path) == 0) and is_mp4_out:
            # Retry MP4 remux without incompatible bitmap subtitles so metadata still applies
            cmd_nosub = ["ffmpeg", "-hide_banner", "-y", "-i", in_path, "-map", "0:v:0?", "-map", "0:a?", "-sn", "-c", "copy", "-max_interleave_delta", "0", "-ignore_unknown", "-movflags", "+faststart", *ren_alang_args, *build_ffmpeg_metadata_args(meta_tag, include_subs=False, is_mp4=True), out_path]
            rc, _, err = await _run_cmd(cmd_nosub, timeout=900)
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
@app.on_callback_query(filters.regex("^mtool:trim"), group=0)
async def trim_menu_callbacks(client: Client, cb: CallbackQuery):
    data_str = cb.data.decode("utf-8", errors="ignore") if isinstance(cb.data, bytes) else str(cb.data or "")
    parts = data_str.split(":")
    action = parts[1] if len(parts) > 1 else ""
    token = parts[2] if len(parts) > 2 else ""
    LOGGER.info(f"Trim callback received: action={action} token={token} user={cb.from_user.id if cb.from_user else None}")
    await handle_trim_rename_callback(cb, action, token)


@app.on_callback_query(filters.regex("^mtool:"), group=1)
async def media_tools_callbacks(client: Client, cb: CallbackQuery):
    _cleanup_expired_sessions()
    data_str = cb.data.decode("utf-8", errors="ignore") if isinstance(cb.data, bytes) else str(cb.data or "")
    parts = data_str.split(":")
    action = parts[1] if len(parts) > 1 else ""
    token = parts[2] if len(parts) > 2 else ""

    if action == "noop":
        await _safe_answer_cb(cb)
        return
    if action.startswith("trim"):
        return
    if action in ("mergego", "mergeclr", "mergecancel", "mergename", "mergelang", "mergepage"):
        await _handle_merge_callback(client, cb, action, token)
        return
    if action == "muxcancel":
        key = (cb.message.chat.id, cb.from_user.id)
        _MUX_SESSIONS.pop(key, None)
        await _safe_answer_cb(cb, "Cancelled.")
        try:
            await cb.message.delete()
        except Exception:
            pass
        return

    sess = _MTOOL_SESSIONS.get(token)
    if action == "close":
        if sess:
            if cb.from_user.id != sess["uid"]:
                await _safe_answer_cb(cb, "Only the requester can close this menu.", show_alert=True)
                return
            _MTOOL_SESSIONS.pop(token, None)
            _cleanup_dir(sess.get("workdir"))
        await _safe_answer_cb(cb, "Closed.")
        try:
            await cb.message.delete()
        except Exception:
            pass
        return

    if not sess:
        await _safe_answer_cb(cb, "⏳ Session expired. Run the command again.", show_alert=True)
        return

    if cb.from_user.id != sess["uid"]:
        await _safe_answer_cb(cb, "Only the requester can use these buttons.", show_alert=True)
        return

    try:
        if action == "mitxt":
            doc = memory_file(name=sess["name"], contents=sess["txt"], bytes=True)
            await _safe_answer_cb(cb, "📄 Sending full MediaInfo report...")
            mi_cap = f"📄 {bsc(f'{BOT_NAME} • FULL MEDIAINFO REPORT')}\n<i>⚡ {BOT_HANDLE}</i>"
            if cb.from_user and cb.message and cb.message.chat and cb.message.chat.id != cb.from_user.id:
                try:
                    await client.send_document(chat_id=cb.from_user.id, document=doc, caption=mi_cap)
                except Exception:
                    await cb.message.reply_document(document=doc, caption=mi_cap)
            else:
                await cb.message.reply_document(document=doc, caption=mi_cap)

        elif action == "ext":
            if sess.get("running"):
                await _safe_answer_cb(cb, "⏳ Extraction already in progress...", show_alert=True)
                return
            tid = parts[3] if len(parts) > 3 else ""
            track = sess["tracks"].get(tid)
            if not track:
                await _safe_answer_cb(cb, "Track not found.", show_alert=True)
                return
            sess["expires"] = time.time() + _MTOOL_TTL
            selected = sess.setdefault("selected", set())
            if tid in selected:
                selected.remove(tid)
                await _safe_answer_cb(cb, f"Deselected {tid.upper()}")
            else:
                selected.add(tid)
                await _safe_answer_cb(cb, f"Selected {tid.upper()} ({len(selected)} total)")
            text, kb = _render_extract_page(token, sess, page=sess.get("page", 0))
            try:
                await cb.message.edit_text(text, reply_markup=kb)
            except Exception:
                pass

        elif action == "extselall":
            if sess.get("running"):
                await _safe_answer_cb(cb, "⏳ Extraction already in progress...", show_alert=True)
                return
            sess["expires"] = time.time() + _MTOOL_TTL
            sess["selected"] = set(sess.get("ordered_tids") or sess["tracks"].keys())
            await _safe_answer_cb(cb, f"Selected all {len(sess['selected'])} tracks!")
            text, kb = _render_extract_page(token, sess, page=sess.get("page", 0))
            try:
                await cb.message.edit_text(text, reply_markup=kb)
            except Exception:
                pass

        elif action == "extclr":
            if sess.get("running"):
                await _safe_answer_cb(cb, "⏳ Extraction already in progress...", show_alert=True)
                return
            sess["expires"] = time.time() + _MTOOL_TTL
            sess["selected"] = set()
            await _safe_answer_cb(cb, "Cleared selection.")
            text, kb = _render_extract_page(token, sess, page=sess.get("page", 0))
            try:
                await cb.message.edit_text(text, reply_markup=kb)
            except Exception:
                pass

        elif action == "extselaud":
            if sess.get("running"):
                await _safe_answer_cb(cb, "⏳ Extraction already in progress...", show_alert=True)
                return
            sess["expires"] = time.time() + _MTOOL_TTL
            selected = sess.setdefault("selected", set())
            aud_tids = {tid for tid, t in sess["tracks"].items() if t["kind"] == "audio"}
            if aud_tids and aud_tids.issubset(selected):
                selected -= aud_tids
                await _safe_answer_cb(cb, "Deselected all audio tracks.")
            else:
                selected |= aud_tids
                await _safe_answer_cb(cb, f"Selected all {len(aud_tids)} audio tracks!")
            text, kb = _render_extract_page(token, sess, page=sess.get("page", 0))
            try:
                await cb.message.edit_text(text, reply_markup=kb)
            except Exception:
                pass

        elif action == "extselsub":
            if sess.get("running"):
                await _safe_answer_cb(cb, "⏳ Extraction already in progress...", show_alert=True)
                return
            sess["expires"] = time.time() + _MTOOL_TTL
            selected = sess.setdefault("selected", set())
            sub_tids = {tid for tid, t in sess["tracks"].items() if t["kind"] == "subtitle"}
            if sub_tids and sub_tids.issubset(selected):
                selected -= sub_tids
                await _safe_answer_cb(cb, "Deselected all subtitle tracks.")
            else:
                selected |= sub_tids
                await _safe_answer_cb(cb, f"Selected all {len(sub_tids)} subtitle tracks!")
            text, kb = _render_extract_page(token, sess, page=sess.get("page", 0))
            try:
                await cb.message.edit_text(text, reply_markup=kb)
            except Exception:
                pass

        elif action == "extpage":
            if sess.get("running"):
                await _safe_answer_cb(cb, "⏳ Extraction already in progress...", show_alert=True)
                return
            sess["expires"] = time.time() + _MTOOL_TTL
            page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
            text, kb = _render_extract_page(token, sess, page=page)
            await _safe_answer_cb(cb)
            try:
                await cb.message.edit_text(text, reply_markup=kb)
            except Exception:
                pass

        elif action == "extdone":
            if sess.get("running"):
                await _safe_answer_cb(cb, "⏳ Extraction already running...", show_alert=True)
                return
            ordered = sess.get("ordered_tids") or list(sess["tracks"].keys())
            selected = sess.get("selected") or set()
            chosen_tids = [tid for tid in ordered if tid in selected and tid in sess["tracks"]]
            if not chosen_tids:
                await _safe_answer_cb(cb, "⚠️ Select at least 1 track (or tap Select All) first!", show_alert=True)
                return
            sess["running"] = True
            await _safe_answer_cb(cb, f"🚀 Extracting {len(chosen_tids)} track(s) losslessly (zero encode)...")
            await _extract_selected_tracks(cb.message, token, sess, chosen_tids, target_uid=cb.from_user.id)

        elif action == "extallsub":
            if sess.get("running"):
                await _safe_answer_cb(cb, "⏳ Extraction already running...", show_alert=True)
                return
            ordered = sess.get("ordered_tids") or list(sess["tracks"].keys())
            sub_tids = [tid for tid in ordered if sess["tracks"].get(tid, {}).get("kind") == "subtitle"]
            if not sub_tids:
                await _safe_answer_cb(cb, "No subtitles available.", show_alert=True)
                return
            sess["running"] = True
            await _safe_answer_cb(cb, f"🚀 Extracting {len(sub_tids)} subtitle track(s) losslessly...")
            await _extract_selected_tracks(cb.message, token, sess, sub_tids, target_uid=cb.from_user.id)

    except Exception as e:
        LOGGER.error(f"Media tools callback error ({action}): {e}")
        try:
            await _safe_answer_cb(cb, f"Error: {str(e)[:120]}", show_alert=True)
        except Exception:
            pass


async def _send_extracted_track_file(
    status_msg: Message,
    origin_msg: Message,
    out_path: str,
    track: dict,
    tid: str,
    target_uid: int | None = None,
):
    fsize = os.path.getsize(out_path)
    kind_upper = track["kind"].upper()
    cap = (
        f"╭── {bsc(f'🎛 EXTRACTED {kind_upper} TRACK')}\n"
        f"│ ▸ {sc('Track')}: <code>{tid.upper()}</code>  •  {sc('Language')}: <code>{html.escape(track['lang'])}</code>\n"
        f"│ ▸ {sc('Codec')}: <code>{track['codec'].upper()}</code>  •  {sc('Size')}: <code>{humanbytes(fsize)}</code>\n"
        f"│ ▸ {sc('Mode')}: <code>100% Lossless Copy (Zero Encode)</code>\n"
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
    )
    ext_thumb_uid = target_uid or (origin_msg.from_user.id if (origin_msg and getattr(origin_msg, "from_user", None)) else None)
    custom_thumb, _ = await get_user_thumb_path(ext_thumb_uid)
    # Route >20 MB extracted tracks via User Session (cbgram + MTProto max speed) when configured
    if fsize > 20 * 1024 * 1024:
        user_client = await get_user_client()
        targets = await _get_target_channels()
        if user_client and targets:
            await upload_via_user_session(
                origin_msg or status_msg,
                status_msg,
                out_path,
                cap,
                time.time(),
                thumb=custom_thumb,
                as_doc=True,
                parse_mode=enums.ParseMode.HTML,
            )
            return

    if target_uid and status_msg.chat and status_msg.chat.id != target_uid:
        try:
            await app.send_document(chat_id=target_uid, document=out_path, thumb=custom_thumb, caption=cap)
            return
        except Exception:
            pass
    await status_msg.reply_document(document=out_path, thumb=custom_thumb, caption=cap)


async def _extract_single_track_lossless(in_path: str, workdir: str, track: dict, tid: str) -> str:
    """Strictly lossless (-c copy) single-track extraction with .mka/.mks container fallback. Never re-encodes."""
    base = os.path.splitext(os.path.basename(in_path))[0]
    codec = track["codec"]
    default_ext = "mka" if track["kind"] == "audio" else "mks"
    ext = _CODEC_EXT_MAP.get(codec, default_ext)
    out_name = _sanitize_filename(f"{base}_{tid}_{track['lang']}.{ext}")
    out_path = os.path.join(workdir, out_name)

    strip_flags = ["-vn", "-sn", "-c:a", "copy"] if track["kind"] == "audio" else ["-vn", "-an", "-c:s", "copy"]
    cmd = ["ffmpeg", "-hide_banner", "-y", "-i", in_path, "-map", f"0:{track['stream_index']}", *strip_flags, out_path]
    rc, _, err = await _run_cmd(cmd, timeout=300)
    if rc == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
        return out_path

    # Clean partial output and retry lossless stream copy into Matroska (.mka/.mks) — still ZERO re-encoding
    if os.path.isfile(out_path):
        try:
            os.remove(out_path)
        except OSError:
            pass
    if ext != default_ext:
        fallback_name = _sanitize_filename(f"{base}_{tid}_{track['lang']}.{default_ext}")
        fallback_path = os.path.join(workdir, fallback_name)
        cmd_fb = ["ffmpeg", "-hide_banner", "-y", "-i", in_path, "-map", f"0:{track['stream_index']}", *strip_flags, fallback_path]
        rc2, _, err2 = await _run_cmd(cmd_fb, timeout=300)
        if rc2 == 0 and os.path.isfile(fallback_path) and os.path.getsize(fallback_path) > 0:
            return fallback_path
        err = err2 or err
    raise RuntimeError(err[-250:] if err else f"Failed to stream-copy track {tid}.")


async def _extract_selected_tracks(
    status_msg: Message,
    token: str,
    sess: dict,
    chosen_tids: list[str],
    target_uid: int | None = None,
):
    in_path = sess["file"]
    workdir = sess["workdir"]
    origin_msg = sess.get("origin_msg") or status_msg
    base = os.path.splitext(os.path.basename(in_path))[0]
    total = len(chosen_tids)

    try:
        try:
            await status_msg.edit_text(
                f"╭── {bsc(f'🎛 {BOT_NAME} • EXTRACTING TRACKS')}\n"
                f"│ ▸ {sc('Selected')}: <code>{total} track(s)</code>\n"
                f"│ ▸ {sc('Mode')}: <code>100% Lossless Copy (Zero Re-Encode)</code>\n"
                f"│ ▸ {sc('Status')}: <code>Demuxing streams...</code>\n"
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
            )
        except Exception:
            pass

        # Fast single-pass FFmpeg demux (-i once, -c copy for all selected tracks)
        planned: list[tuple[str, dict, str]] = []
        multi_cmd = ["ffmpeg", "-hide_banner", "-y", "-i", in_path]
        for tid in chosen_tids:
            track = sess["tracks"][tid]
            default_ext = "mka" if track["kind"] == "audio" else "mks"
            ext = _CODEC_EXT_MAP.get(track["codec"], default_ext)
            out_name = _sanitize_filename(f"{base}_{tid}_{track['lang']}.{ext}")
            out_path = os.path.join(workdir, out_name)
            planned.append((tid, track, out_path))
            strip_flags = ["-vn", "-sn", "-c:a", "copy"] if track["kind"] == "audio" else ["-vn", "-an", "-c:s", "copy"]
            multi_cmd += ["-map", f"0:{track['stream_index']}", *strip_flags, out_path]

        await _run_cmd(multi_cmd, timeout=max(300, total * 120))

        # Verify each extracted track; retry any missing track individually with lossless .mka/.mks fallback
        ready: list[tuple[str, dict, str]] = []
        failed: list[str] = []
        for tid, track, out_path in planned:
            if os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
                ready.append((tid, track, out_path))
                continue
            try:
                fixed_path = await _extract_single_track_lossless(in_path, workdir, track, tid)
                ready.append((tid, track, fixed_path))
            except Exception as ex:
                LOGGER.warning(f"Extract track {tid} failed: {ex}")
                failed.append(f"{tid.upper()} ({track['lang']})")

        # Upload all extracted tracks sequentially with live status updates
        sent_count = 0
        for idx, (tid, track, out_path) in enumerate(ready, 1):
            try:
                await status_msg.edit_text(
                    f"╭── {bsc(f'📤 {BOT_NAME} • UPLOADING TRACKS ({idx}/{len(ready)})')}\n"
                    f"│ ▸ {sc('Current')}: <code>{tid.upper()} • {html.escape(track['lang'])} ({track['codec'].upper()})</code>\n"
                    f"│ ▸ {sc('Size')}: <code>{humanbytes(os.path.getsize(out_path))}</code>\n"
                    f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
                )
            except Exception:
                pass
            try:
                await _send_extracted_track_file(status_msg, origin_msg, out_path, track, tid, target_uid=target_uid)
                sent_count += 1
            except Exception as up_err:
                LOGGER.error(f"Upload extracted track {tid} failed: {up_err}")
                failed.append(f"{tid.upper()} (upload error)")
            finally:
                if os.path.isfile(out_path):
                    try:
                        os.remove(out_path)
                    except OSError:
                        pass

        fail_line = f"\n│ ▸ {sc('Failed')}: <code>{html.escape(', '.join(failed[:5]))}</code>" if failed else ""
        try:
            await status_msg.edit_text(
                f"╭── {bsc(f'✅ {BOT_NAME} • EXTRACT COMPLETE')}\n"
                f"│ ▸ {sc('Extracted')}: <code>{sent_count}/{total} track(s)</code>\n"
                f"│ ▸ {sc('Mode')}: <code>100% Lossless Copy (Zero Re-Encode)</code>{fail_line}\n"
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
            )
        except Exception:
            pass
    finally:
        _MTOOL_SESSIONS.pop(token, None)
        _cleanup_dir(workdir)


async def _extract_and_send_track(msg: Message, in_path: str, workdir: str, track: dict, tid: str, target_uid: int | None = None):
    out_path = await _extract_single_track_lossless(in_path, workdir, track, tid)
    try:
        await _send_extracted_track_file(msg, msg, out_path, track, tid, target_uid=target_uid)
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
_ARCHIVE_EXTS = (".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".tbz2", ".txz", ".zip", ".rar", ".7z", ".tar")


def _is_archive_name(name: str) -> bool:
    low = (name or "").strip().lower()
    return any(low.endswith(ext) for ext in _ARCHIVE_EXTS)


def _strip_archive_ext(name: str) -> str:
    s = (name or "").strip()
    low = s.lower()
    for ext in _ARCHIVE_EXTS:
        if low.endswith(ext):
            return s[:-len(ext)].strip(" ._-") or s
    stem, _ = os.path.splitext(s)
    return stem.strip(" ._-") or s


def _is_gdrive_url(url: str) -> bool:
    low = (url or "").strip().lower()
    return ("drive.google.com" in low) or ("docs.google.com" in low)


def _natural_sort_key(text: str):
    return [int(c) if c.isdigit() else c.lower() for c in re.split(r"(\d+)", str(text or ""))]


async def _extract_archive_to_dir(archive_path: str, extract_dir: str):
    os.makedirs(extract_dir, exist_ok=True)
    low = archive_path.lower()

    if low.endswith(".zip"):
        def _unzip():
            with zipfile.ZipFile(archive_path, "r") as zf:
                for member in zf.infolist():
                    if member.is_dir():
                        continue
                    rel = os.path.normpath(member.filename).lstrip("/\\")
                    if rel.startswith("..") or "__MACOSX" in rel.split(os.sep):
                        continue
                    dest = os.path.join(extract_dir, rel)
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    with zf.open(member) as src_f, open(dest, "wb") as dst_f:
                        shutil.copyfileobj(src_f, dst_f)
        await asyncio.to_thread(_unzip)
        return

    if low.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")):
        def _untar():
            with tarfile.open(archive_path, "r:*") as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    rel = os.path.normpath(member.name).lstrip("/\\")
                    if rel.startswith("..") or "__MACOSX" in rel.split(os.sep):
                        continue
                    dest = os.path.join(extract_dir, rel)
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    src_f = tf.extractfile(member)
                    if src_f:
                        with src_f, open(dest, "wb") as dst_f:
                            shutil.copyfileobj(src_f, dst_f)
        await asyncio.to_thread(_untar)
        return

    if shutil.which("7z"):
        rc, _, err = await _run_cmd(["7z", "x", "-y", f"-o{extract_dir}", archive_path], timeout=900)
        if rc == 0:
            return
    if low.endswith(".rar") and shutil.which("unrar"):
        rc, _, err = await _run_cmd(["unrar", "x", "-o+", archive_path, extract_dir + "/"], timeout=900)
        if rc == 0:
            return
    raise RuntimeError(f"Could not extract archive: {os.path.basename(archive_path)}")


def _collect_media_from_path(root_path: str, video_files: list, audio_tracks: list, sub_tracks: list, default_lang: str = None):
    if os.path.isfile(root_path):
        low = root_path.lower()
        if low.endswith(_AUDIO_EXTS):
            audio_tracks.append((root_path, default_lang or "und"))
        elif low.endswith(_SUB_EXTS):
            sub_tracks.append((root_path, default_lang or "eng"))
        elif low.endswith(_VIDEO_EXTS):
            video_files.append(root_path)
        return

    if not os.path.isdir(root_path):
        return

    all_files = []
    for dp, dirs, fnames in os.walk(root_path):
        dirs[:] = sorted([d for d in dirs if d != "__MACOSX" and not d.startswith(".")], key=_natural_sort_key)
        for fn in sorted(fnames, key=_natural_sort_key):
            if fn.startswith("."):
                continue
            all_files.append(os.path.join(dp, fn))

    all_files.sort(key=lambda p: _natural_sort_key(os.path.relpath(p, root_path)))
    for fp in all_files:
        low = fp.lower()
        if low.endswith(_VIDEO_EXTS):
            video_files.append(fp)
        elif low.endswith(_AUDIO_EXTS):
            audio_tracks.append((fp, default_lang or "und"))
        elif low.endswith(_SUB_EXTS):
            sub_tracks.append((fp, default_lang or "eng"))


async def _lossless_concat_audios(audio_files: list, out_path: str, workdir: str, status: Message, meta_tag: str = None, default_lang: str = None) -> str:
    """Concatenate 2+ audio files losslessly first; auto-fallback to clean AAC .m4a if codecs differ."""
    list_txt = os.path.join(workdir, "audio_concat.txt")
    with open(list_txt, "w", encoding="utf-8") as lf:
        for ap in audio_files:
            escaped = os.path.abspath(ap).replace("'", "'\\''")
            lf.write(f"file '{escaped}'\n")

    cmd_copy = [
        "ffmpeg", "-hide_banner", "-y",
        "-f", "concat", "-safe", "0",
        "-i", list_txt,
        "-c", "copy",
    ]
    if meta_tag:
        cmd_copy += ["-metadata", f"title={meta_tag}"]
    if default_lang:
        cmd_copy += ["-metadata:s:a:0", f"language={default_lang}"]
    cmd_copy.append(out_path)

    try:
        await status.edit_text(f"🎵 {bsc(f'MERGING {len(audio_files)} AUDIO FILES (LOSSLESS)...')}")
    except Exception:
        pass

    rc, _, _ = await _run_cmd(cmd_copy, timeout=900)
    if rc == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
        return out_path

    fallback_out = os.path.splitext(out_path)[0] + ".m4a"
    try:
        await status.edit_text(f"🎵 {bsc(f'MERGING {len(audio_files)} MIXED AUDIO FILES (AAC)...')}")
    except Exception:
        pass

    cmd_re = ["ffmpeg", "-hide_banner", "-y"]
    for ap in audio_files:
        cmd_re += ["-i", ap]
    f_inputs = "".join(f"[{i}:a:0]" for i in range(len(audio_files)))
    cmd_re += [
        "-filter_complex", f"{f_inputs}concat=n={len(audio_files)}:v=0:a=1[aout]",
        "-map", "[aout]",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
    ]
    if meta_tag:
        cmd_re += ["-metadata", f"title={meta_tag}"]
    if default_lang:
        cmd_re += ["-metadata:s:a:0", f"language={default_lang}"]
    cmd_re.append(fallback_out)

    rc2, _, err2 = await _run_cmd(cmd_re, timeout=1200)
    if rc2 != 0 or not os.path.isfile(fallback_out) or os.path.getsize(fallback_out) == 0:
        raise RuntimeError(err2[-350:] if err2 else "Audio merge failed.")
    return fallback_out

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
    if msg.audio or msg.voice:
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
    if msg and msg.document:
        fname = (msg.document.file_name or "").lower()
        mime = (msg.document.mime_type or "").lower()
        if _is_archive_name(fname) or any(k in mime for k in ("zip", "rar", "7z", "tar", "compressed")):
            return "archive"
    return None


def _classify_url(url: str) -> str:
    if _is_gdrive_url(url):
        return "gdrive"
    clean = url.split("?")[0].lower()
    if _is_archive_name(clean):
        return "archive"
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
    items = msess["items"]
    v_cnt = sum(1 for it in items if it.get("media_type") == "video")
    if v_cnt < 1:
        return None
    for idx, it in enumerate(items):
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
    merge_task_opts = msess.get("task_opts") or {}

    if post_mode in ("encode", "compress"):
        q_lbl = ", ".join(format_quality_label(q, post_mode, codec_ov) for q in qualities)
        mode_lbl = f"Merge → {q_lbl}"
    else:
        mode_lbl = "Lossless Merge + Metadata (Zero Re-Encode)"

    v_cnt = sum(1 for it in items if it.get("media_type") == "video")
    a_cnt = sum(1 for it in items if it.get("media_type") == "audio")
    s_cnt = sum(1 for it in items if it.get("media_type") == "sub")
    p_cnt = sum(1 for it in items if it.get("media_type") in ("archive", "gdrive"))

    count_parts = []
    if v_cnt or (not a_cnt and not s_cnt and not p_cnt):
        count_parts.append(f"🎬 {v_cnt}")
    if a_cnt:
        count_parts.append(f"🎵 {a_cnt}")
    if s_cnt:
        count_parts.append(f"💬 {s_cnt}")
    if p_cnt:
        count_parts.append(f"📦 {p_cnt}")
    counts_str = "  •  ".join(count_parts)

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
                badge = (
                    "📁" if mtype == "gdrive"
                    else ("🔗📦" if mtype == "archive"
                          else ("🔗🎵" if mtype == "audio" else ("🔗💬" if mtype == "sub" else "🔗")))
                )
            else:
                badge = (
                    "📦" if mtype == "archive"
                    else ("🎵" if mtype == "audio" else ("💬" if mtype == "sub" else "📹"))
                )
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
    can_merge = (len(items) >= 2 and (v_cnt >= 1 or a_cnt >= 2)) or (p_cnt >= 1)
    if can_merge:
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
    has_en_cm = bool(parsed.get("has_flag"))
    has_wr = bool(parsed.get("wr"))
    merge_wr_regions = list(parsed.get("wr_regions") or [])
    if has_wr and not merge_wr_regions:
        merge_wr_regions = ["tr:m"]
    post_mode = parsed["mode"] if has_en_cm else ("encode" if has_wr else None)
    qualities = parsed["qualities"] if has_en_cm else [None]
    codec_ov = parsed["codec"] if has_en_cm else None
    merge_task_opts = build_task_opts(parsed, wr_regions_override=merge_wr_regions)

    name_arg = parsed.get("custom_name") or ""
    if not name_arg and not init_urls and not has_en_cm and not has_wr and arg_str and not arg_str.startswith("-"):
        name_arg = arg_str

    has_explicit_name = bool(name_arg)
    out_name = (
        _sanitize_filename(name_arg, f"{BOT_NAME}_Merged_{int(time.time())}.mkv")
        if name_arg
        else "Auto (Original Fetched Name)"
    )
    if has_explicit_name and not os.path.splitext(out_name)[1]:
        _ext_ov = (merge_task_opts.get("ext") or "mkv").lower()
        out_name += f".{_ext_ov}"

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
        "has_explicit_name": has_explicit_name,
        "post_mode": post_mode,
        "qualities": qualities,
        "codec": codec_ov,
        "task_opts": merge_task_opts,
        "items": items,
        "expires": time.time() + _MTOOL_TTL,
        "panel_msg": None,
        "running": False,
        "awaiting_name": False,
        "awaiting_lang_idx": None,
        "debounce_task": None,
    }
    auto_pack = (
        len(items) >= 1
        and all(it.get("media_type") in ("archive", "gdrive") for it in items)
    )
    if auto_pack:
        msess["running"] = True
        status_msg = await message.reply_text(
            f"📦 {bsc(f'{BOT_NAME} • AUTO-MERGE STARTED (DOWNLOAD → EXTRACT → MERGE)...')}"
        )
        asyncio.create_task(_execute_video_merge(client, status_msg, msess))
        return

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
        a_cnt = sum(1 for it in msess["items"] if it.get("media_type") == "audio")
        p_cnt = sum(1 for it in msess["items"] if it.get("media_type") in ("archive", "gdrive"))
        can_merge = (len(msess["items"]) >= 2 and (v_cnt >= 1 or a_cnt >= 2)) or (p_cnt >= 1)
        if not can_merge:
            await cb.answer("Add 2+ videos, 2+ audios, video+audio/sub, or a ZIP/Drive pack!", show_alert=True)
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
    item_sz = _msg_file_size(media_msg)
    update_task(
        stage=f"Downloading [{idx}/{total_items}]",
        filename=fname,
        percent=0.0,
        processed="0 B",
        total=humanbytes(item_sz) if item_sz > 0 else "Unknown",
        speed="Starting...",
        elapsed="0s",
        eta="Calculating...",
    )
    try:
        await status.edit_text(
            _render_standalone_bar(
                f"DOWNLOADING [{idx}/{total_items}] • {fname[:24]}",
                0.0,
                "0 B",
                humanbytes(item_sz) if item_sz > 0 else "Detecting...",
                "Connecting...",
                "0s",
                "Calculating...",
            ),
            reply_markup=progress_buttons(),
        )
    except Exception:
        pass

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
        if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
            try:
                val = int(line.split("=", 1)[1])
                if val > 0:
                    cur_us = val
            except ValueError:
                pass
        elif line.startswith("out_time="):
            raw_ot = line.split("=", 1)[1].strip()
            ot_sec = _parse_timestamp(raw_ot)
            if ot_sec is not None and ot_sec > 0:
                cur_us = int(ot_sec * 1_000_000)
        elif line.startswith("total_size="):
            try:
                cur_size = max(0, int(line.split("=", 1)[1]))
            except ValueError:
                pass
        elif line.startswith("progress="):
            now = time.time()
            is_end = line.endswith("end")
            if is_end or (now - last_edit) >= 2.0:
                last_edit = now
                elapsed = max(0.1, now - start_t)
                cur_sec = cur_us / 1_000_000.0
                out_bytes = cur_size or (os.path.getsize(out_path) if os.path.isfile(out_path) else 0)
                if is_end:
                    pct = 100.0
                elif total_dur > 0 and cur_sec > 0:
                    pct = min(99.5, (cur_sec / total_dur) * 100.0)
                elif total_in_bytes > 0 and out_bytes > 0:
                    pct = min(99.5, (out_bytes / total_in_bytes) * 100.0)
                else:
                    pct = 0.0

                spd_bps = out_bytes / elapsed if out_bytes > 0 else 0.0
                rem_bytes = max(0, total_in_bytes - out_bytes)
                eta_s = (rem_bytes / spd_bps) if spd_bps > 0 else 0.0
                spd_txt = f"{humanbytes(spd_bps)}/s"
                eta_txt = TimeFormatter(eta_s) if not is_end else "0s"

                update_task(
                    stage=stage_title,
                    percent=pct,
                    processed=humanbytes(out_bytes),
                    total=humanbytes(total_in_bytes),
                    speed=spd_txt,
                    elapsed=TimeFormatter(elapsed),
                    eta=eta_txt,
                )

                try:
                    await status.edit_text(
                        _render_standalone_bar(
                            stage_title,
                            pct,
                            humanbytes(out_bytes),
                            humanbytes(total_in_bytes),
                            spd_txt,
                            TimeFormatter(elapsed),
                            eta_txt,
                        ),
                        reply_markup=progress_buttons(),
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



async def _run_mkvmerge_with_bar(
    cmd: list,
    out_path: str,
    total_in_bytes: int,
    status: Message,
    stage_title: str,
) -> tuple[bool, str]:
    """Run mkvmerge losslessly while streaming live Progress: XX% into our 12-block progress bar."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    start_t = time.time()
    last_edit = 0.0
    out_lines = []

    update_task(
        stage=stage_title,
        percent=0.0,
        processed="0 B",
        total=humanbytes(total_in_bytes),
        speed="MKVToolNix",
        elapsed="0s",
        eta="Calculating...",
    )
    try:
        await status.edit_text(
            _render_standalone_bar(
                stage_title,
                0.0,
                "0 B",
                humanbytes(total_in_bytes),
                "MKVToolNix",
                "0s",
                "Calculating...",
            ),
            reply_markup=progress_buttons(),
        )
    except Exception:
        pass

    buf = b""
    while True:
        chunk = await proc.stdout.read(256)
        if not chunk:
            break
        buf += chunk
        while b"\r" in buf or b"\n" in buf:
            idx_r = buf.find(b"\r")
            idx_n = buf.find(b"\n")
            idxs = [x for x in (idx_r, idx_n) if x != -1]
            cut = min(idxs)
            raw_line = buf[:cut]
            buf = buf[cut + 1 :]
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            m = re.search(r"Progress:\s*(\d+(?:\.\d+)?)%", line)
            if m:
                pct = min(100.0, float(m.group(1)))
                now = time.time()
                if pct >= 100.0 or (now - last_edit) >= 2.0:
                    last_edit = now
                    elapsed = max(0.1, now - start_t)
                    out_bytes = os.path.getsize(out_path) if os.path.isfile(out_path) else int((pct / 100.0) * total_in_bytes)
                    spd_bps = out_bytes / elapsed if out_bytes > 0 else 0.0
                    rem_bytes = max(0, total_in_bytes - out_bytes)
                    eta_s = (rem_bytes / spd_bps) if (spd_bps > 0 and pct < 100.0) else 0.0
                    spd_txt = f"{humanbytes(spd_bps)}/s"
                    eta_txt = TimeFormatter(eta_s) if pct < 100.0 else "0s"
                    update_task(
                        stage=stage_title,
                        percent=pct,
                        processed=humanbytes(out_bytes),
                        total=humanbytes(total_in_bytes),
                        speed=spd_txt,
                        elapsed=TimeFormatter(elapsed),
                        eta=eta_txt,
                    )
                    try:
                        await status.edit_text(
                            _render_standalone_bar(
                                stage_title,
                                pct,
                                humanbytes(out_bytes),
                                humanbytes(total_in_bytes),
                                spd_txt,
                                TimeFormatter(elapsed),
                                eta_txt,
                            ),
                            reply_markup=progress_buttons(),
                        )
                    except Exception:
                        pass
            else:
                out_lines.append(line)

    await proc.wait()
    # mkvmerge returns 0 (OK) or 1 (OK with minor warnings); 2 = error
    ok = proc.returncode in (0, 1) and os.path.isfile(out_path) and os.path.getsize(out_path) > 0
    return ok, "\n".join(out_lines[-12:])


async def _lossless_concat_videos(
    video_files: list[str],
    concat_out: str,
    workdir: str,
    status: Message,
    meta_tag: str | None = None,
) -> str:
    """
    Bulletproof 3-tier 100% LOSSLESS video concatenation (zero re-encoding) that preserves
    ALL video, audio, and subtitle tracks:
      Tier 1: mkvmerge (MKVToolNix) — natively appends multi-track MKV/MP4 keeping all video, audio, subs & attachments.
      Tier 2: FFmpeg concat demuxer with explicit -map 0:v -map 0:a? -map 0:s? (skips broken data/attachment streams) + genpts/igndts.
      Tier 3: Stream-aligned lossless remux into uniform MKV parts (keeping all common V/A/S tracks) -> mkvmerge / FFmpeg concat.
    """
    total_dur = sum(get_duration(p) or 0 for p in video_files)
    total_in_bytes = sum(os.path.getsize(p) for p in video_files if os.path.isfile(p))
    stage_title = f"MERGING ({len(video_files)} VIDEOS)"
    want_mp4 = concat_out.lower().endswith(".mp4")
    mkv_target = os.path.join(workdir, "merged_mkvmerge.mkv") if want_mp4 else concat_out
    last_err = ""

    # ── TIER 1: mkvmerge (Best lossless multi-track appender) ──
    mkvmerge_bin = shutil.which("mkvmerge")
    if mkvmerge_bin:
        cmd_mkv = [mkvmerge_bin, "-o", mkv_target]
        if meta_tag:
            cmd_mkv += ["--title", meta_tag]
        cmd_mkv.append(video_files[0])
        for vf in video_files[1:]:
            cmd_mkv += ["+", vf]

        ok, mkv_err = await _run_mkvmerge_with_bar(cmd_mkv, mkv_target, total_in_bytes, status, stage_title)
        if ok:
            if want_mp4:
                cmd_remux = [
                    "ffmpeg", "-hide_banner", "-y",
                    "-i", mkv_target,
                    "-map", "0:v", "-map", "0:a?", "-map", "0:s?",
                    "-c", "copy", "-movflags", "+faststart",
                    concat_out,
                ]
                try:
                    await _run_ffmpeg_with_merge_bar(cmd_remux, concat_out, total_dur, total_in_bytes, status, "REMUXING TO MP4")
                    return concat_out
                except Exception:
                    # Fallback: keep lossless .mkv output if MP4 container rejects MKV subtitle codecs (ASS/PGS)
                    mkv_final = os.path.splitext(concat_out)[0] + ".mkv"
                    shutil.move(mkv_target, mkv_final)
                    return mkv_final
            return mkv_target
        last_err = f"mkvmerge: {mkv_err[-240:]}"
        LOGGER.warning(f"Tier 1 mkvmerge failed, trying Tier 2 FFmpeg lossless concat: {last_err}")
        if os.path.isfile(mkv_target):
            try:
                os.remove(mkv_target)
            except OSError:
                pass

    # ── TIER 2: FFmpeg concat demuxer keeping ALL video, audio & subtitle streams (skipping broken data/attachments) ──
    list_txt = os.path.join(workdir, "concat_list.txt")
    with open(list_txt, "w", encoding="utf-8") as lf:
        for vp in video_files:
            escaped = os.path.abspath(vp).replace("'", "'\\''")
            lf.write(f"file '{escaped}'\n")

    ff_target = os.path.splitext(concat_out)[0] + ".mkv" if want_mp4 else concat_out
    cmd_concat = [
        "ffmpeg", "-hide_banner", "-y",
        "-f", "concat", "-safe", "0",
        "-fflags", "+genpts+igndts",
        "-i", list_txt,
        "-map", "0:v",
        "-map", "0:a?",
        "-map", "0:s?",
        "-c", "copy",
        "-max_interleave_delta", "0",
        "-avoid_negative_ts", "make_zero",
        "-ignore_unknown",
    ]
    if meta_tag:
        cmd_concat += [
            "-metadata", f"title={meta_tag}",
            "-metadata:s:v", f"title={meta_tag}",
            "-metadata:s:a", f"title={meta_tag}",
            "-metadata:s:s", f"title={meta_tag}",
        ]
    cmd_concat.append(ff_target)
    try:
        await _run_ffmpeg_with_merge_bar(cmd_concat, ff_target, total_dur, total_in_bytes, status, stage_title)
        return ff_target
    except Exception as e2:
        last_err = str(e2)
        LOGGER.warning(f"Tier 2 FFmpeg concat failed, trying Tier 3 stream-aligned lossless concat: {last_err}")
        if os.path.isfile(ff_target):
            try:
                os.remove(ff_target)
            except OSError:
                pass

    # ── TIER 3: Stream-aligned lossless remux (normalize container/track counts) -> mkvmerge / FFmpeg concat ──
    probes = [await _probe_media(vp) for vp in video_files]
    v_counts = [sum(1 for st in (pr.get("streams") or []) if st.get("codec_type") == "video" and not (st.get("disposition") or {}).get("attached_pic")) for pr in probes]
    a_counts = [sum(1 for st in (pr.get("streams") or []) if st.get("codec_type") == "audio") for pr in probes]
    s_counts = [sum(1 for st in (pr.get("streams") or []) if st.get("codec_type") == "subtitle") for pr in probes]
    min_v = max(1, min(v_counts)) if v_counts else 1
    min_a = min(a_counts) if a_counts else 0
    min_s = min(s_counts) if s_counts else 0

    norm_dir = os.path.join(workdir, "norm_parts")
    os.makedirs(norm_dir, exist_ok=True)
    norm_files = []
    for i, vp in enumerate(video_files, 1):
        np = os.path.join(norm_dir, f"norm_{i:03d}.mkv")
        cmd_n = ["ffmpeg", "-hide_banner", "-y", "-fflags", "+genpts+igndts", "-i", vp]
        for vi in range(min_v):
            cmd_n += ["-map", f"0:v:{vi}"]
        for ai in range(min_a):
            cmd_n += ["-map", f"0:a:{ai}?"]
        for si in range(min_s):
            cmd_n += ["-map", f"0:s:{si}?"]
        cmd_n += ["-c", "copy", "-avoid_negative_ts", "make_zero", np]
        await _run_ffmpeg_with_merge_bar(
            cmd_n,
            np,
            get_duration(vp) or 0,
            os.path.getsize(vp) if os.path.isfile(vp) else 0,
            status,
            f"ALIGNING TRACKS [{i}/{len(video_files)}]",
        )
        norm_files.append(np)

    if mkvmerge_bin:
        cmd_mkv3 = [mkvmerge_bin, "-o", ff_target]
        if meta_tag:
            cmd_mkv3 += ["--title", meta_tag]
        cmd_mkv3.append(norm_files[0])
        for nf in norm_files[1:]:
            cmd_mkv3 += ["+", nf]
        ok3, err3 = await _run_mkvmerge_with_bar(cmd_mkv3, ff_target, total_in_bytes, status, stage_title)
        if ok3:
            return ff_target
        last_err = f"mkvmerge-aligned: {err3[-240:]}"

    list_txt3 = os.path.join(workdir, "concat_list_norm.txt")
    with open(list_txt3, "w", encoding="utf-8") as lf:
        for np in norm_files:
            escaped = os.path.abspath(np).replace("'", "'\\''")
            lf.write(f"file '{escaped}'\n")
    cmd_concat3 = [
        "ffmpeg", "-hide_banner", "-y",
        "-f", "concat", "-safe", "0",
        "-fflags", "+genpts+igndts",
        "-i", list_txt3,
        "-map", "0:v", "-map", "0:a?", "-map", "0:s?",
        "-c", "copy",
        "-max_interleave_delta", "0",
        "-avoid_negative_ts", "make_zero",
        ff_target,
    ]
    await _run_ffmpeg_with_merge_bar(cmd_concat3, ff_target, total_dur, total_in_bytes, status, stage_title)
    return ff_target


async def _execute_video_merge(client: Client, status: Message, msess: dict):
    uid = msess["uid"]
    items = msess["items"]
    out_name = msess["out_name"]
    post_mode = msess.get("post_mode")
    qualities = msess.get("qualities") or [None]
    codec_ov = msess.get("codec")
    merge_task_opts = msess.get("task_opts") or {}
    origin_msg = msess["origin_msg"]

    workdir = os.path.join(download_dir, f"merge_{uid}_{int(time.time())}")
    out_dir = os.path.join(encode_dir, f"merge_{uid}_{int(time.time())}")
    extra_encoded_path = None
    start_task(
        user_id=uid,
        chat_id=origin_msg.chat.id if origin_msg and origin_msg.chat else 0,
        filename=out_name,
        stage=f"Downloading [1/{len(items)}]",
        mode=post_mode or "merge",
        quality=f"Merge ({len(items)} items)",
    )
    try:
        os.makedirs(workdir, exist_ok=True)
        os.makedirs(out_dir, exist_ok=True)

        video_files = []
        audio_tracks = []   # list of (path, lang)
        sub_tracks = []     # list of (path, lang)
        has_explicit_name = bool(msess.get("has_explicit_name"))
        fetched_base_name = None

        # ── STAGE 1: STRICTLY SEQUENTIAL 1-BY-1 DOWNLOAD (TG / DIRECT URL / GDRIVE FILE & FOLDER / ARCHIVE) ──
        for idx, it in enumerate(items, 1):
            part_dir = os.path.join(workdir, f"p{idx:03d}")
            os.makedirs(part_dir, exist_ok=True)
            if it["kind"] == "url" and _is_gdrive_url(it["url"]):
                from ..utils.uploads.drive.download import Downloader as GDriveDownloader
                update_task(
                    stage=f"Downloading Drive [{idx}/{len(items)}]",
                    filename=it["name"],
                    percent=0.0,
                    processed="0 B",
                    total="Drive API",
                    speed="Connecting...",
                    elapsed="0s",
                    eta="Calculating...",
                )
                try:
                    await status.edit_text(f"📥 {bsc(f'DOWNLOADING FROM GOOGLE DRIVE [{idx}/{len(items)}]...')}")
                except Exception:
                    pass
                gd = GDriveDownloader()
                p, orig_gd_name = await gd.download_to_dir(status, it["url"], part_dir, allow_folder=True)
                if not fetched_base_name and orig_gd_name:
                    fetched_base_name = _strip_archive_ext(orig_gd_name)
            elif it["kind"] == "url":
                update_task(
                    stage=f"Downloading Link [{idx}/{len(items)}]",
                    filename=it["name"],
                    percent=0.0,
                    processed="0 B",
                    total="Detecting...",
                    speed="Connecting...",
                    elapsed="0s",
                    eta="Calculating...",
                )
                try:
                    await status.edit_text(
                        _render_standalone_bar(
                            f"DOWNLOADING LINK [{idx}/{len(items)}] • {it['name'][:22]}",
                            0.0,
                            "0 B",
                            "Detecting...",
                            "ARIA2C 16x",
                            "0s",
                            "Calculating...",
                        ),
                        reply_markup=progress_buttons(),
                    )
                except Exception:
                    pass
                p = await handle_url(it["url"], part_dir, status, auto_name=True)
                if not fetched_base_name and p:
                    fetched_base_name = _strip_archive_ext(os.path.basename(p))
            else:
                p = await _download_tg_item_sequential(client, it["msg"], status, part_dir, idx, len(items))
                if not fetched_base_name and p:
                    fetched_base_name = _strip_archive_ext(os.path.basename(p))

            if os.path.isdir(p):
                _collect_media_from_path(p, video_files, audio_tracks, sub_tracks, default_lang=it.get("lang"))
                continue
            if os.path.isfile(p) and _is_archive_name(p):
                ext_dir = os.path.join(part_dir, "extracted")
                try:
                    await status.edit_text(f"📦 {bsc(f'EXTRACTING ARCHIVE: {os.path.basename(p)[:40]}...')}")
                except Exception:
                    pass
                await _extract_archive_to_dir(p, ext_dir)
                try:
                    os.remove(p)
                except OSError:
                    pass
                _collect_media_from_path(ext_dir, video_files, audio_tracks, sub_tracks, default_lang=it.get("lang"))
                continue

            mtype = it.get("media_type", "video")
            low_p = p.lower()
            if mtype in ("video", "archive", "gdrive") and low_p.endswith(_AUDIO_EXTS):
                mtype = "audio"
            elif mtype in ("video", "archive", "gdrive") and low_p.endswith(_SUB_EXTS):
                mtype = "sub"

            if mtype == "audio":
                audio_tracks.append((p, it.get("lang") or "und"))
            elif mtype == "sub":
                sub_tracks.append((p, it.get("lang") or "eng"))
            else:
                video_files.append(p)

        # Resolve output filename from original fetched name (just changing extension) when -n was NOT explicitly set
        _ext_ov = (merge_task_opts.get("ext") or "").lower()
        if not has_explicit_name:
            base_stem = fetched_base_name
            if not base_stem:
                if video_files:
                    base_stem = os.path.splitext(os.path.basename(video_files[0]))[0]
                elif audio_tracks:
                    base_stem = os.path.splitext(os.path.basename(audio_tracks[0][0]))[0]
                else:
                    base_stem = f"{BOT_NAME}_Merged_{int(time.time())}"
            if not video_files and len(audio_tracks) >= 2:
                a_ext = f".{_ext_ov}" if _ext_ov else (os.path.splitext(audio_tracks[0][0])[1].lower() or ".m4a")
                out_name = _sanitize_filename(f"{base_stem}{a_ext}", f"{BOT_NAME}_Merged.m4a")
            else:
                v_ext = f".{_ext_ov}" if _ext_ov else ".mkv"
                out_name = _sanitize_filename(f"{base_stem}{v_ext}", f"{BOT_NAME}_Merged.mkv")

        default_audio_lang = normalize_iso_lang(await db.get_default_audio_lang(uid))

        # Support Audio + Audio merge when no video files are present
        if not video_files and len(audio_tracks) >= 2:
            meta_tag = None
            if (not merge_task_opts.get("no_meta")) and await db.get_metadata_w(uid):
                meta_tag = await db.get_user_metadata(uid) or await db.get_custom_metadata() or f"Encoded By {BOT_HANDLE}"
            audio_out = await _lossless_concat_audios(
                [ap for ap, _ in audio_tracks],
                os.path.join(out_dir, out_name),
                workdir,
                status,
                meta_tag=meta_tag,
                default_lang=default_audio_lang,
            )
            _cleanup_dir(workdir)
            _m_up = merge_task_opts.get("upload_as")
            await upload_to_tg(audio_out, origin_msg, status, force_video=(_m_up == "video"), force_doc=(_m_up == "doc"))
            await _finish_upload_status(status, origin_msg, os.path.basename(audio_out))
            return

        if not video_files:
            raise RuntimeError("No video files (or 2+ audio files) found to merge.")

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
            concat_out = os.path.join(workdir, "concat_base.mkv") if has_extra_tracks else os.path.join(out_dir, out_name)
            merged_video_path = await _lossless_concat_videos(
                video_files=video_files,
                concat_out=concat_out,
                workdir=workdir,
                status=status,
                meta_tag=None if has_extra_tracks else meta_tag,
            )

        final_path = merged_video_path

        if has_extra_tracks:
            probe = await _probe_media(merged_video_path)
            base_streams = probe.get("streams") or []
            existing_a = sum(1 for s in base_streams if s.get("codec_type") == "audio")
            existing_s = sum(1 for s in base_streams if s.get("codec_type") == "subtitle")

            mux_out = os.path.join(out_dir, out_name)
            cmd_mux = ["ffmpeg", "-hide_banner", "-y", "-i", merged_video_path]
            map_args = ["-map", "0:v", "-map", "0:a?", "-map", "0:s?"]
            meta_args = []

            if default_audio_lang:
                base_a_idx = 0
                for st in base_streams:
                    if st.get("codec_type") == "audio":
                        st_tags = st.get("tags") or {}
                        st_lang = st_tags.get("language") or st_tags.get("LANGUAGE") or ""
                        if is_untagged_lang(st_lang):
                            meta_args += [f"-metadata:s:a:{base_a_idx}", f"language={default_audio_lang}"]
                        base_a_idx += 1

            inp_idx = 1
            for a_path, a_lang in audio_tracks:
                eff_a_lang = default_audio_lang if (default_audio_lang and is_untagged_lang(a_lang)) else a_lang
                cmd_mux += ["-i", a_path]
                map_args += ["-map", f"{inp_idx}:a:0"]
                meta_args += [f"-metadata:s:a:{existing_a}", f"language={eff_a_lang}"]
                existing_a += 1
                inp_idx += 1

            for s_path, s_lang in sub_tracks:
                cmd_mux += ["-i", s_path]
                map_args += ["-map", f"{inp_idx}:0"]
                meta_args += [f"-metadata:s:s:{existing_s}", f"language={s_lang}"]
                existing_s += 1
                inp_idx += 1

            cmd_mux += map_args + ["-c", "copy", "-max_interleave_delta", "0", "-ignore_unknown"] + meta_args
            if meta_tag:
                cmd_mux += [
                    *build_ffmpeg_metadata_args(meta_tag, include_video=True, include_audio=True, include_subs=True),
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

        if default_audio_lang and not has_extra_tracks and post_mode not in ("encode", "compress") and os.path.isfile(final_path):
            m_alang_args = build_default_audio_lang_args(
                final_path,
                default_audio_lang,
                probed_langs=await probe_audio_langs_async(final_path),
            )
            if m_alang_args:
                tagged_tmp = os.path.join(out_dir, f"tagged_{os.path.basename(final_path)}")
                rc_t, _, _ = await _run_cmd(
                    ["ffmpeg", "-hide_banner", "-y", "-i", final_path, "-map", "0", "-c", "copy", *m_alang_args, tagged_tmp],
                    timeout=600,
                )
                if rc_t == 0 and os.path.isfile(tagged_tmp) and os.path.getsize(tagged_tmp) > 0:
                    shutil.move(tagged_tmp, final_path)
                elif os.path.isfile(tagged_tmp):
                    try:
                        os.remove(tagged_tmp)
                    except OSError:
                        pass

        # Free downloaded parts before post-processing / uploading
        _cleanup_dir(workdir)

        # ── STAGE 3 & 4: ENCODE/COMPRESS ONLY WHEN -en OR -cm WAS USED, THEN UPLOAD ──
        if post_mode in ("encode", "compress"):
            multi_q = len(qualities) > 1
            for q_idx, q_res in enumerate(qualities, 1):
                q_lbl = format_quality_label(q_res, post_mode, codec_ov)
                pass_info = f"Pass {q_idx}/{len(qualities)} • {q_lbl}" if multi_q else q_lbl
                f_sz = os.path.getsize(final_path) if os.path.isfile(final_path) else 0
                update_task(
                    stage=f"Post-Merge {post_mode.title()}",
                    filename=out_name,
                    quality=pass_info,
                    percent=0.0,
                    processed="0 B",
                    total=humanbytes(f_sz),
                    speed="Starting FFmpeg...",
                    eta="Calculating...",
                )
                try:
                    await status.edit_text(
                        _render_standalone_bar(
                            f"POST-MERGE {post_mode.upper()} ({pass_info})",
                            0.0,
                            "0 B",
                            humanbytes(f_sz),
                            "Starting FFmpeg...",
                            "0s",
                            "Calculating...",
                        ),
                        reply_markup=progress_buttons(),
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
                    task_opts=merge_task_opts,
                )
                if not enc_out or not os.path.isfile(enc_out):
                    raise RuntimeError(get_last_encode_error() or f"Post-merge {post_mode} failed.")
                extra_encoded_path = enc_out
                _m_up = merge_task_opts.get("upload_as")
                await upload_to_tg(enc_out, origin_msg, status, force_video=(_m_up == "video"), force_doc=(_m_up == "doc"))
                if os.path.isfile(enc_out):
                    try:
                        os.remove(enc_out)
                    except OSError:
                        pass
                extra_encoded_path = None
        else:
            _m_up = merge_task_opts.get("upload_as")
            await upload_to_tg(final_path, origin_msg, status, force_video=(_m_up == "video"), force_doc=(_m_up == "doc"))
        await _finish_upload_status(status, origin_msg, os.path.basename(final_path))
    except Exception as e:
        LOGGER.error(f"Merge error: {e}")
        await status.edit_text(f"❌ {bsc('MERGE FAILED')}: <code>{html.escape(str(e)[:400])}</code>")
    finally:
        clear_task()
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

    media_msg, url_arg, arg_str = _extract_source_and_args(message)
    if (not media_msg or not _is_video_like(media_msg)) and not url_arg:
        await message.reply_text(
            f"╭── {bsc('💬 LOSSLESS SUBTITLE MUXER')}\n"
            f"│ {sc('Reply to any video/file or pass a direct link with')} <code>/addsub [lang]</code>\n"
            f"│ <i>{sc('Example')}:</i> <code>/addsub tel</code> {sc('or')} <code>/addsub https://link/v.mkv eng</code>\n"
            f"│ {sc('Then send your')} <code>.srt</code> / <code>.ass</code> / <code>.vtt</code> {sc('file or link.')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    parts = arg_str.split()
    lang = re.sub(r"[^a-zA-Z]", "", parts[0])[:3].lower() if parts else "eng"
    lang = lang or "eng"
    v_label = _media_display_name(media_msg) if media_msg else _url_short_label(url_arg)

    key = (message.chat.id, message.from_user.id)
    panel = await message.reply_text(
        f"╭── {bsc('💬 SEND SUBTITLE FILE OR LINK NOW')}\n"
        f"│ ▸ {sc('Video')}: <code>{html.escape(v_label[:60])}</code>\n"
        f"│ ▸ {sc('Language Tag')}: <code>{lang.upper()}</code>\n"
        f"│ {sc('Send your')} <code>.srt</code> / <code>.ass</code> / <code>.vtt</code> {sc('file or direct link within 120s.')}\n"
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
        reply_markup=InlineKeyboardMarkup([[btn("✖️ Cancel", callback_data="mtool:muxcancel:0", style="danger")]]),
    )
    _MUX_SESSIONS[key] = {
        "mode": "sub",
        "video_msg": media_msg,
        "video_url": url_arg,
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

    media_msg, url_arg, arg_str = _extract_source_and_args(message)
    if (not media_msg or not _is_video_like(media_msg)) and not url_arg:
        await message.reply_text(
            f"╭── {bsc('🎵 LOSSLESS AUDIO TRACK MUXER')}\n"
            f"│ {sc('Reply to any video/file or pass a direct link with')} <code>/addaudio [lang]</code>\n"
            f"│ <i>{sc('Example')}:</i> <code>/addaudio tel</code> {sc('or')} <code>/addaudio https://link/v.mkv hin</code>\n"
            f"│ {sc('Then send your')} <code>.m4a</code> / <code>.aac</code> / <code>.mp3</code> / <code>.opus</code> / <code>.ac3</code> {sc('file or link.')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        return

    parts = arg_str.split()
    user_def_lang = normalize_iso_lang(await db.get_default_audio_lang(message.from_user.id))
    lang = re.sub(r"[^a-zA-Z]", "", parts[0])[:3].lower() if parts else (user_def_lang or "und")
    lang = lang or user_def_lang or "und"
    v_label = _media_display_name(media_msg) if media_msg else _url_short_label(url_arg)

    key = (message.chat.id, message.from_user.id)
    panel = await message.reply_text(
        f"╭── {bsc('🎵 SEND AUDIO FILE OR LINK NOW')}\n"
        f"│ ▸ {sc('Video')}: <code>{html.escape(v_label[:60])}</code>\n"
        f"│ ▸ {sc('Language Tag')}: <code>{lang.upper()}</code>\n"
        f"│ {sc('Send your audio track file or direct link within 120s (lossless mux).')}\n"
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>",
        reply_markup=InlineKeyboardMarkup([[btn("✖️ Cancel", callback_data="mtool:muxcancel:0", style="danger")]]),
    )
    _MUX_SESSIONS[key] = {
        "mode": "audio",
        "video_msg": media_msg,
        "video_url": url_arg,
        "origin_msg": message,
        "panel_msg": panel,
        "lang": lang,
        "expires": time.time() + 120,
    }


@app.on_message(filters.command(["done", "cancel"]), group=0)
async def trim_done_cancel_command(client: Client, message: Message):
    try:
        await handle_trim_rename_text(message)
    except Exception as e:
        LOGGER.error(f"Trim /done /cancel handler error: {e}")


@app.on_message(filters.incoming, group=1)
async def trim_rename_text_listener(client: Client, message: Message):
    try:
        await handle_trim_rename_text(message)
    except Exception as e:
        LOGGER.error(f"Trim rename text listener error: {e}")
    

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
                msess["has_explicit_name"] = True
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
    trk_url_m = _ANY_URL_RE.search(message.text or message.caption or "")
    trk_url = trk_url_m.group(0).rstrip(".,;)\]>") if trk_url_m else None
    trk_msg = None

    if not trk_url:
        if mode == "sub":
            if not message.document:
                return
            fname = (message.document.file_name or "").lower()
            if not fname.endswith(_SUB_EXTS):
                await message.reply_text(f"❌ {bsc('PLEASE SEND A .SRT, .ASS, OR .VTT SUBTITLE FILE OR LINK.')}")
                return
            trk_msg = message
        else:
            if not _is_audio_like(message):
                await message.reply_text(f"❌ {bsc('PLEASE SEND AN AUDIO FILE OR LINK (.M4A, .AAC, .MP3, .OPUS, .AC3, .FLAC).')}")
                return
            trk_msg = message

    _MUX_SESSIONS.pop(key, None)
    status = mux["panel_msg"]
    uid = message.from_user.id
    workdir = os.path.join(download_dir, f"mux_{mode}_{uid}_{int(time.time())}")
    out_dir = os.path.join(encode_dir, f"mux_{mode}_{uid}_{int(time.time())}")
    try:
        os.makedirs(workdir, exist_ok=True)
        os.makedirs(out_dir, exist_ok=True)
        vid_path = await _download_media_source(client, mux.get("video_msg"), mux.get("video_url"), status, os.path.join(workdir, "v"))
        trk_path = await _download_media_source(client, trk_msg, trk_url, status, os.path.join(workdir, "t"))

        probe = await _probe_media(vid_path)
        streams = probe.get("streams") or []
        base = os.path.splitext(os.path.basename(vid_path))[0]
        out_path = os.path.join(out_dir, f"{base}_{'Subbed' if mode == 'sub' else 'DualAudio'}.mkv")

        lang = mux["lang"]
        mux_def_lang = normalize_iso_lang(await db.get_default_audio_lang(uid))
        mux_base_alang_args = []
        if mux_def_lang:
            base_ai = 0
            for st in streams:
                if st.get("codec_type") == "audio":
                    st_t = st.get("tags") or {}
                    st_l = st_t.get("language") or st_t.get("LANGUAGE") or ""
                    if is_untagged_lang(st_l):
                        mux_base_alang_args += [f"-metadata:s:a:{base_ai}", f"language={mux_def_lang}"]
                    base_ai += 1
        mux_meta_tag = await resolve_user_metadata(uid)
        mux_meta_args = build_ffmpeg_metadata_args(mux_meta_tag, is_mp4=False)
        if mode == "sub":
            existing_subs = sum(1 for s in streams if s.get("codec_type") == "subtitle")
            await status.edit_text(f"💬 {bsc(f'SOFT-MUXING {lang.upper()} SUBTITLE (LOSSLESS)...')}")
            cmd = [
                "ffmpeg", "-hide_banner", "-y",
                "-i", vid_path, "-i", trk_path,
                "-map", "0:v", "-map", "0:a?", "-map", "0:s?", "-map", "1:0",
                "-c", "copy", "-max_interleave_delta", "0", "-ignore_unknown",
                *mux_meta_args,
                f"-metadata:s:s:{existing_subs}", f"language={lang}",
                *mux_base_alang_args,
                out_path,
            ]
        else:
            existing_aud = sum(1 for s in streams if s.get("codec_type") == "audio")
            await status.edit_text(f"🎵 {bsc(f'MUXING {lang.upper()} AUDIO TRACK (LOSSLESS)...')}")
            cmd = [
                "ffmpeg", "-hide_banner", "-y",
                "-i", vid_path, "-i", trk_path,
                "-map", "0:v", "-map", "0:a?", "-map", "0:s?", "-map", "1:a:0",
                "-c", "copy", "-max_interleave_delta", "0", "-ignore_unknown",
                *mux_meta_args,
                f"-metadata:s:a:{existing_aud}", f"language={lang}",
                *mux_base_alang_args,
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
