import asyncio
import html
import os
import re
import time
import traceback

from pyrogram.errors.exceptions.bad_request_400 import (
    MessageIdInvalid,
    MessageNotModified,
)

from .. import BOT_HANDLE, BOT_NAME, LOGGER, data, download_dir, video_mimetype
from ..video_utils.audio_selector import AudioSelect
from ..video_utils.wm_remover import WatermarkRemoverSelect
from .cmd_parser import (
    build_task_opts,
    effective_task_mode,
    format_pipeline_summary,
    parse_command_flags,
)
from .direct_link_generator import direct_link_generator
from .display_progress import progress_for_pyrogram
from .encoding import get_duration, get_media_streams
from .trim_renamer import prompt_trim_ranges_input
from .helper import (
    delete_downloads,
    get_zip_folder,
    handle_encode,
    handle_extract,
    handle_url,
)
from .task_tracker import clear_task, start_task
from .ui_style import bsc, sc
from .uploads.drive import _get_file_id
from .uploads.drive.download import Downloader


async def on_task_complete():
    clear_task()
    delete_downloads()
    if not data:
        return
    del data[0]
    if not data:
        return
    message = data[0]

    text_content = message.text or message.caption

    if text_content:
        parsed = parse_command_flags(text_content)
        command = parsed["cmd"]
        if "/ddl" in command:
            await handle_tasks(message, "url")
        elif "/batch" in command:
            await handle_tasks(message, "batch")
        elif "/dl" in command:
            await handle_tasks(message, "url" if _resolve_task_url(message, parsed) else "tg")
        elif "/af" in command:
            await handle_tasks(message, "af")
        elif command in ("/wr", "/delogo", "/remwm"):
            await handle_tasks(message, "url" if _resolve_task_url(message, parsed) else "tg")
        elif command in ("/en", "/encode", "/cm", "/compress"):
            await handle_tasks(message, "url" if _resolve_task_url(message, parsed) else "tg")
        else:
            if message.document or message.video:
                if message.document and message.document.mime_type not in video_mimetype:
                    await on_task_complete()
                    return
                await handle_tasks(message, "tg")
    else:
        if message.document and message.document.mime_type not in video_mimetype:
            await on_task_complete()
            return
        await handle_tasks(message, "tg")


async def handle_tasks(message, mode):
    msg = None
    try:
        _p = parse_command_flags(message.text or message.caption)
        _init_name = _p.get("custom_name") or (
            (message.reply_to_message.video.file_name if (message.reply_to_message and message.reply_to_message.video) else None)
            or (message.reply_to_message.document.file_name if (message.reply_to_message and message.reply_to_message.document) else None)
            or (message.video.file_name if message.video else None)
            or (message.document.file_name if message.document else None)
            or ("Fetching link filename..." if _p.get("url") else "Media Task")
        )
        _q_str = ",".join(f"{q}p" if q and q != "OG" else "Source" for q in _p["qualities"])
        if _p.get("codec"):
            _c_disp = "H.265" if _p["codec"] == "h265" else "H.264"
            _q_str = f"{_q_str} • {_c_disp}"
        _pipe_badges = format_pipeline_summary(_p)
        if _pipe_badges:
            _q_str = f"{_q_str} • {_pipe_badges}"
        start_task(
            user_id=message.from_user.id if message.from_user else 0,
            chat_id=message.chat.id if message.chat else 0,
            filename=_init_name,
            stage="Downloading",
            mode=effective_task_mode(_p),
            quality=_q_str,
        )
        msg = await message.reply_text(f"💠 {bsc(f'{BOT_NAME} • INITIALIZING DOWNLOAD...')}")
        if mode == "tg":
            await tg_task(message, msg)
        elif mode == "url":
            await url_task(message, msg)
        elif mode == "af":
            await af_task(message, msg)
        else:
            await batch_task(message, msg)
    except MessageNotModified:
        pass
    except IndexError:
        return
    except MessageIdInvalid:
        if msg:
            try:
                await msg.edit(f"🛑 {bsc('DOWNLOAD CANCELLED!')}")
            except Exception:
                pass
    except FileNotFoundError:
        LOGGER.error("[FileNotFoundError]: Process may have been cancelled.")
        LOGGER.error(traceback.format_exc())
    except Exception as e:
        LOGGER.error(traceback.format_exc())
        await message.reply(text=f"❌ {bsc('ERROR')}: <code>{html.escape(str(e))}</code>")
    finally:
        await on_task_complete()


async def _run_single_media_pipeline(filepath: str, message, msg, parsed: dict):
    """
    Unified multi-flag single-task pipeline:
      1. Optional Interactive Audio Track Manager (/af or -af flag)
      2. Optional Watermark Removal (/wr or -wr flag: instant preset/coords OR visual selector)
      3. Single-Pass FFmpeg (lossless copy OR encode/compress/delogo + trim + crf + preset + metadata + subs)
      4. Max-Speed Upload (honoring -doc / -vid overrides)
    """
    audio_map = None

    # Step 1: Interactive Audio Track Manager when /af or -af is active (unless -mute was explicitly passed)
    if parsed.get("af") and not parsed.get("mute"):
        streams = get_media_streams(filepath)
        audio_count = sum(1 for s in streams if s.get("codec_type") == "audio") if streams else 0
        if audio_count < 1:
            # If user ONLY ran /af with no other processing flags, stop cleanly and inform them
            if parsed.get("cmd") == "/af" and not parsed.get("has_flag") and not parsed.get("wr") and not parsed.get("trim"):
                await msg.edit(
                    f"ℹ️ {bsc('THIS FILE HAS NO AUDIO TRACKS.')}\n"
                    f"{sc('At least 1 audio track is required for')} <code>/af</code>. {sc('Use')} <code>/dl</code> {sc('to process directly.')}"
                )
                if os.path.isfile(filepath):
                    try:
                        os.remove(filepath)
                    except OSError:
                        pass
                return
        else:
            selector = AudioSelect(message._client, message)
            try:
                await msg.delete()
            except Exception:
                pass
            audio_map, _ = await selector.get_buttons(streams)
            if audio_map == -1:
                if os.path.isfile(filepath):
                    try:
                        os.remove(filepath)
                    except OSError:
                        pass
                return
            msg = await message.reply(f"🎬 {bsc(f'{BOT_NAME} • CONTINUING PIPELINE...')}")

    # Step 2: Watermark Removal (-wr / /wr)
    active_wr_regions = list(parsed.get("wr_regions") or [])
    if parsed.get("wr") and not active_wr_regions:
        try:
            await msg.delete()
        except Exception:
            pass
        wr_picker = WatermarkRemoverSelect(message._client, message, filepath)
        wr_res = await wr_picker.get_regions()
        if wr_res == -1:
            if os.path.isfile(filepath):
                try:
                    os.remove(filepath)
                except OSError:
                    pass
            return
        active_wr_regions = list(wr_res or [])
        msg = await message.reply(f"🎬 {bsc(f'{BOT_NAME} • STARTING PROCESS...')}")

    # Step 2b: Interactive Trim Range Input when -trim / -cut flag was passed without timestamps
    parsed_eff = dict(parsed)
    if parsed_eff.get("trim_flag") and not parsed_eff.get("trims"):
        dur_s = None
        try:
            dur_s = await asyncio.to_thread(get_duration, filepath)
        except Exception:
            dur_s = None
        chosen_ranges, msg = await prompt_trim_ranges_input(
            msg,
            message,
            media_name=os.path.basename(filepath),
            duration=dur_s,
        )
        if not chosen_ranges:
            if os.path.isfile(filepath):
                try:
                    os.remove(filepath)
                except OSError:
                    pass
            return
        parsed_eff["trims"] = chosen_ranges
        parsed_eff["trim"] = chosen_ranges[0]

    # Recompute effective mode (if user tapped Skip WR and no -en/-cm/-h.264/-h.265 was set, stays lossless copy!)
    parsed_eff["wr"] = bool(active_wr_regions)
    parsed_eff["wr_regions"] = active_wr_regions
    eff_mode = effective_task_mode(parsed_eff)
    task_opts = build_task_opts(parsed_eff, wr_regions_override=active_wr_regions)

    pipe_lbl = format_pipeline_summary(parsed_eff, wr_regions=active_wr_regions)
    start_hdr = f"🎬 {BOT_NAME} • STARTING PROCESS..."
    if pipe_lbl:
        start_hdr = f"🎬 {BOT_NAME} • {pipe_lbl}"
    try:
        await msg.edit(f"{bsc(start_hdr)}")
    except Exception:
        pass

    await handle_encode(
        filepath,
        message,
        msg,
        audio_map=audio_map,
        mode=eff_mode,
        qualities=parsed["qualities"],
        custom_name=parsed["custom_name"],
        codec_override=parsed["codec"],
        task_opts=task_opts,
    )


async def tg_task(message, msg):
    parsed = parse_command_flags(message.text or message.caption)
    filepath = await handle_tg_down(message, msg)
    if not filepath:
        await msg.edit(f"❌ {bsc('DOWNLOAD FAILED OR NO MEDIA FILE FOUND.')}")
        return
    await _run_single_media_pipeline(filepath, message, msg, parsed)


async def af_task(message, msg):
    parsed = parse_command_flags(message.text or message.caption)
    parsed["af"] = True
    url = _resolve_task_url(message, parsed)
    if url:
        filepath = await handle_download_url(message, msg, False, parsed=parsed)
    else:
        filepath = await handle_tg_down(message, msg)
    if not filepath:
        await msg.edit(f"❌ {bsc('DOWNLOAD FAILED OR NO MEDIA FILE FOUND.')}")
        return
    await _run_single_media_pipeline(filepath, message, msg, parsed)


async def url_task(message, msg):
    parsed = parse_command_flags(message.text or message.caption)
    filepath = await handle_download_url(message, msg, False, parsed=parsed)
    if not filepath:
        return
    await _run_single_media_pipeline(filepath, message, msg, parsed)


async def batch_task(message, msg):
    parsed = parse_command_flags(message.text or message.caption)
    if _resolve_task_url(message, parsed):
        filepath = await handle_download_url(message, msg, True, parsed=parsed)
    elif message.reply_to_message:
        filepath = await handle_tg_down(message, msg, mode="reply")
    else:
        filepath = await handle_download_url(message, msg, True, parsed=parsed)
    if not filepath:
        await msg.edit(f"❌ {bsc('NO ARCHIVE OR FOLDER FOUND FOR BATCH TASK!')}")
        return
    if os.path.isfile(filepath):
        try:
            path = await get_zip_folder(filepath)
        except IndexError:
            await msg.edit(f"❌ {bsc('UNSUPPORTED ARCHIVE FORMAT FOR /BATCH!')}")
            return
        await handle_extract(filepath)
        if not os.path.isdir(path):
            await msg.edit(f"❌ {bsc('ARCHIVE EXTRACTION FAILED!')}")
            return
        filepath = path
    if os.path.isdir(filepath):
        path = filepath
    else:
        await msg.edit(f"❌ {bsc('BATCH SOURCE COULD NOT BE RESOLVED.')}")
        return

    # In unattended batch mode, bare -wr defaults to top-right medium ('tr:m')
    batch_wr_regions = list(parsed.get("wr_regions") or [])
    if parsed.get("wr") and not batch_wr_regions:
        batch_wr_regions = ["tr:m"]
    eff_mode = effective_task_mode(parsed)
    task_opts = build_task_opts(parsed, wr_regions_override=batch_wr_regions)
    batch_lbl = "BATCH PROCESS" if eff_mode == "copy" else ("BATCH COMPRESS" if eff_mode == "compress" else "BATCH ENCODE")
    item_lbl = "PROCESSING" if eff_mode == "copy" else ("COMPRESSING" if eff_mode == "compress" else "ENCODING")
    batch_tag = "#PROCESSEDFILES" if eff_mode == "copy" else "#ENCODEDFILES"

    await msg.edit(f"📦 {bsc(f'{BOT_NAME} • {batch_lbl} STARTED!')}")
    sentfiles = []
    for dirpath, _subdir, files_ in sorted(os.walk(path)):
        if "__MACOSX" in dirpath.split(os.sep):
            continue
        for i in sorted(files_):
            if i.startswith("."):
                continue
            msg_ = await message.reply(f"🎬 {bsc(item_lbl)}: <code>{html.escape(i)}</code>")
            fpath = os.path.join(dirpath, i)
            try:
                await msg.edit(f"📦 {bsc(f'{BOT_NAME} • {batch_lbl}')}\n▸ {sc('Current')}: <code>{html.escape(i)}</code>")
            except Exception:
                pass
            try:
                url = await handle_encode(
                    fpath,
                    message,
                    msg_,
                    mode=eff_mode,
                    qualities=parsed["qualities"],
                    codec_override=parsed["codec"],
                    task_opts=task_opts,
                )
            except Exception as e:
                await msg_.edit(f"❌ {bsc('FAILED')}: <code>{html.escape(str(e))}</code>\n<i>{sc('Continuing batch...')}</i>")
                continue
            else:
                sentfiles.append((i, url))

    text = f"✨ {bsc(f'{BOT_NAME} • {batch_tag}')}\n\n"
    quote = True
    first_index = None
    all_amount = 1
    for filename, filelink in sentfiles:
        if filelink and str(filelink).startswith("http"):
            atext = f"• <a href=\"{filelink}\">{html.escape(filename)}</a>\n"
        else:
            atext = f"• {html.escape(filename)}\n"
        futtext = text + atext
        if all_amount > 100 or len(futtext) > 3900:
            thing = await message.reply_text(text, quote=quote, disable_web_page_preview=True)
            if first_index is None:
                first_index = thing
            quote = False
            futtext = atext
            all_amount = 1
            await asyncio.sleep(3)
        all_amount += 1
        text = futtext

    if not sentfiles:
        text = f"ℹ️ {bsc('NO FILES WERE PROCESSED IN THIS BATCH.')}"
    thing = await message.reply_text(text, quote=quote, disable_web_page_preview=True)
    if first_index is None:
        first_index = thing
    summary_link = first_index.link or "See message below"
    await msg.edit(
        f"✅ {bsc(f'{BOT_NAME} • {batch_lbl} COMPLETE!')}\n▸ {sc('Summary')}: {summary_link}",
        disable_web_page_preview=True,
    )


_TASK_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


def _resolve_task_url(message, parsed: dict) -> str | None:
    if parsed.get("url"):
        return parsed["url"]
    if getattr(message, "reply_to_message", None):
        r_txt = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()
        m = _TASK_URL_RE.search(r_txt)
        if m:
            return m.group(0).rstrip(".,;)\]>")
    return None


def _sanitize_filename(name: str) -> str:
    clean = re.sub(r'[\\/*?:"<>|\r\n]+', "_", (name or "").strip())
    clean = clean.strip(". ")
    return clean[:180] if clean else ""


async def handle_download_url(message, msg, batch, parsed=None):
    if parsed is None:
        parsed = parse_command_flags(message.text or message.caption)

    url = _resolve_task_url(message, parsed)
    custom_file_name = parsed.get("custom_name") if not batch else None

    if not url:
        raw_parts = (message.text or message.caption or "").split(None, 1)
        if len(raw_parts) > 1:
            candidate = raw_parts[1].strip().split()[0]
            if candidate.startswith(("http://", "https://")):
                url = candidate

    if not url:
        await msg.edit(f"❌ {bsc('NO VALID URL FOUND IN COMMAND.')}")
        return None

    if "drive.google.com" in url:
        file_id = _get_file_id(url)
        downloader_drive = Downloader()
        if not custom_file_name:
            custom_file_name = downloader_drive.name(file_id)
        custom_file_name = _sanitize_filename(custom_file_name) or f"video_{int(time.time())}.mkv"
        filepath = os.path.join(download_dir, custom_file_name)
        await downloader_drive.handle_drive(msg, url, custom_file_name, batch)
        return filepath

    direct = direct_link_generator(url)
    if direct:
        url = direct

    # If the user explicitly supplied a custom filename (-n or |), save under that name;
    # otherwise let aria2c natively fetch the real server filename via Content-Disposition / redirects.
    if custom_file_name:
        clean_custom = _sanitize_filename(custom_file_name) or f"video_{int(time.time())}.mkv"
        filepath = os.path.join(download_dir, clean_custom)
        return await handle_url(url, filepath, msg, auto_name=False)

    dl_subdir = os.path.join(download_dir, f"aria2_{int(time.time() * 1000)}")
    return await handle_url(url, dl_subdir, msg, auto_name=True)


async def handle_tg_down(message, msg, mode="no_reply"):
    c_time = time.time()

    if message.reply_to_message and (
        message.reply_to_message.video or message.reply_to_message.document or message.reply_to_message.animation
    ):
        target_msg = message.reply_to_message
    elif message.video or message.document or message.animation:
        target_msg = message
    elif mode == "reply" and message.reply_to_message:
        target_msg = message.reply_to_message
    else:
        return None

    try:
        from .user_session import get_user_client
        uc = await get_user_client()
        if uc is not None and getattr(target_msg, "chat", None) and getattr(target_msg, "id", None):
            u_msg = await uc.get_messages(target_msg.chat.id, target_msg.id)
            if u_msg and (u_msg.video or u_msg.document or u_msg.audio):
                path = await uc.download_media(
                    u_msg,
                    file_name=os.path.join(download_dir, ""),
                    progress=progress_for_pyrogram,
                    progress_args=("📥 Downloading (User Session)...", msg, c_time),
                )
                if path and os.path.isfile(path):
                    return path
    except Exception as u_err:
        LOGGER.warning(f"User session download fallback to bot client: {u_err}")

    path = await target_msg.download(
        file_name=os.path.join(download_dir, ""),
        progress=progress_for_pyrogram,
        progress_args=("📥 Downloading from Telegram...", msg, c_time),
    )
    return path
