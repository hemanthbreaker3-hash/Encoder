import asyncio
import json
import math
import os
import re
import subprocess
import time

from hachoir.metadata import extractMetadata
from hachoir.parser import createParser
from pyrogram.errors import FloodWait, MessageNotModified
from pyrogram.types import InlineKeyboardMarkup

from .. import BOT_HANDLE, BOT_NAME, LOGGER, download_dir, encode_dir
from .cmd_parser import KNOWN_VIDEO_EXTS, sanitize_filename
from .database.access_db import db
from .display_progress import TimeFormatter, humanbytes
from .task_tracker import progress_buttons, render_live_progress_card, update_task
from .ui_style import bsc, btn, sc

_FIXED_ASPECT_SCALES = {
    "144": "scale=256:144",
    "240": "scale=426:240",
    "360": "scale=640:360",
    "480": "scale=852:480",
    "540": "scale=960:540",
    "576": "scale=768:576",
    "720": "scale=1280:720",
    "1080": "scale=1920:1080",
    "1440": "scale=2560:1440",
    "2160": "scale=3840:2160",
}

_TEXT_SUB_CODECS = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}

# Stores the last FFmpeg error message for diagnostic display on failure
LAST_ENCODE_ERROR = ""


def get_last_encode_error() -> str:
    return LAST_ENCODE_ERROR


def get_codec(filepath, channel="v:0"):
    try:
        output = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                channel,
                "-show_entries",
                "stream=codec_name,codec_tag_string",
                "-of",
                "default=nokey=1:noprint_wrappers=1",
                filepath,
            ]
        )
        return output.decode("utf-8", errors="replace").split()
    except subprocess.CalledProcessError as e:
        LOGGER.error(f"ffprobe failed for {filepath}: {e}")
        return []
    except Exception as e:
        LOGGER.error(f"ffprobe exception for {filepath}: {e}")
        return []


def get_media_streams(filepath):
    try:
        cmd = ["ffprobe", "-hide_banner", "-print_format", "json", "-show_streams", filepath]
        output = subprocess.check_output(cmd, stderr=subprocess.DEVNULL)
        return json.loads(output.decode("utf-8", errors="replace")).get("streams", [])
    except Exception as e:
        LOGGER.error(f"Failed to get media streams: {e}")
        return []


async def extract_subs(filepath, msg, user_id):
    check = get_codec(filepath, channel="s:0")
    image_sub_codecs = {"hdmv_pgs_subtitle", "pgs", "dvd_subtitle", "dvb_subtitle"}
    if not check or any(c.lower() in image_sub_codecs for c in check):
        return None

    os.makedirs(encode_dir, exist_ok=True)
    output = os.path.join(encode_dir, f"{msg.id}.ass")
    try:
        subprocess.call(["ffmpeg", "-y", "-i", filepath, "-map", "s:0", output])
        try:
            subprocess.call(
                ["mkvextract", "attachments", filepath] + [str(i) for i in range(1, 41)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            LOGGER.warning("mkvextract not found, skipping attachments extraction.")
        except Exception as e:
            LOGGER.error(f"mkvextract failed: {e}")

        if os.name != "nt":
            try:
                subprocess.run(
                    "mv -f *.TTF *.OTF *.TTC *.ttf *.otf *.ttc /usr/share/fonts/ 2>/dev/null; fc-cache -f 2>/dev/null || true",
                    shell=True,
                )
            except Exception as e:
                LOGGER.warning(f"Font cache update skipped: {e}")

        return output if os.path.isfile(output) else None
    except Exception as e:
        LOGGER.error(f"Extract subs failed: {e}")
        return None


def _escape_ffmpeg_filter_path(p: str) -> str:
    return p.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def _parse_hhmmss(ts: str) -> float:
    """Parse FFmpeg out_time=HH:MM:SS.ffffff into seconds."""
    m = re.match(r"(\d+):(\d+):(\d+(?:\.\d+)?)", (ts or "").strip())
    if not m:
        return 0.0
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


async def encode(
    filepath,
    message,
    msg,
    audio_map=None,
    mode="encode",
    res_override=None,
    pass_info=None,
    custom_name=None,
    multi_quality=False,
    codec_override=None,
):
    global LAST_ENCODE_ERROR
    LAST_ENCODE_ERROR = ""

    os.makedirs(download_dir, exist_ok=True)
    os.makedirs(encode_dir, exist_ok=True)

    user_id = message.from_user.id
    ex = await db.get_extensions(user_id)
    path, _extension = os.path.splitext(filepath)
    name = os.path.basename(path)

    is_compress = (mode == "compress")
    r_effective = res_override if res_override else await db.get_resolution(user_id)

    # Default container extension from user /settings
    default_ext = ".mp4" if ex == "MP4" else (".avi" if ex == "AVI" else ".mkv")

    # Apply -n custom output name (with optional explicit extension)
    clean_custom = sanitize_filename(custom_name) if custom_name else ""
    if clean_custom:
        c_stem, c_ext = os.path.splitext(clean_custom)
        if c_ext.lower() in KNOWN_VIDEO_EXTS:
            out_ext = c_ext.lower()
            out_stem = c_stem or name
        else:
            out_ext = default_ext
            out_stem = clean_custom
        if multi_quality and res_override and res_override != "OG":
            out_stem = f"{out_stem} [{res_override}p]"
        elif multi_quality and is_compress:
            out_stem = f"{out_stem} [Compressed]"
        output_filepath = os.path.join(encode_dir, out_stem + out_ext)
    else:
        suffix = ""
        if res_override and res_override != "OG":
            suffix = f"_[{res_override}p_CM]" if is_compress else f"_[{res_override}p]"
        elif is_compress:
            suffix = "_[Compressed]"
        out_ext = default_ext
        output_filepath = os.path.join(encode_dir, name + suffix + out_ext)

    eff_container = out_ext.lstrip(".").upper()
    subtitles_path = os.path.join(encode_dir, f"{msg.id}.ass")

    if os.path.abspath(output_filepath) == os.path.abspath(filepath):
        base, ext = os.path.splitext(output_filepath)
        output_filepath = f"{base}_encoded{ext}"

    if os.path.isfile(output_filepath):
        LOGGER.warning(f'"{output_filepath}": file already exists, overwriting.')
    else:
        LOGGER.info(f"{'Compressing' if is_compress else 'Encoding'} ({r_effective}): {filepath} -> {output_filepath}")

    # Video Codec & Bits (-h.264 / -h.265 override takes priority over /settings & -cm default)
    if codec_override == "h265":
        x265 = True
    elif codec_override == "h264":
        x265 = False
    else:
        x265 = True if is_compress else await db.get_hevc(user_id)
    b_10bit = await db.get_bits(user_id)
    codec_label = "H.265" if x265 else "H.264"
    cmd_args = []

    # Map primary video stream only (avoids crashing on embedded cover art attached_pic streams)
    cmd_args.extend(["-map", "0:v:0", "-map_chapters", "0", "-map_metadata", "0"])

    if x265:
        cmd_args.extend(["-c:v", "libx265"])
        if b_10bit:
            cmd_args.extend(["-pix_fmt", "yuv420p10le"])
        else:
            cmd_args.extend(["-pix_fmt", "yuv420p"])
    else:
        cmd_args.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p"])

    # Preset
    p = await db.get_preset(user_id)
    preset_map = {
        "uf": "ultrafast",
        "sf": "superfast",
        "vf": "veryfast",
        "f": "fast",
        "m": "medium",
        "s": "slow",
    }
    chosen_preset = preset_map.get(p, "superfast")
    if is_compress and chosen_preset in ("ultrafast", "superfast"):
        chosen_preset = "fast"
    cmd_args.extend(["-preset", chosen_preset])

    # Frame Rate
    fr = await db.get_frame(user_id)
    fr_map = {
        "ntsc": "ntsc",
        "pal": "pal",
        "film": "film",
        "23.976": "24000/1001",
        "30": "30",
        "60": "60",
    }
    if fr in fr_map:
        cmd_args.extend(["-r", fr_map[fr]])

    # Tune (apply safely to libx264 only; libx265 uses clean defaults without tune conflicts)
    if not x265:
        tune = await db.get_tune(user_id)
        if tune:
            cmd_args.extend(["-tune", "animation"])
        else:
            cmd_args.extend(["-tune", "film"])

    # Aspect Ratio
    ap = await db.get_aspect(user_id)
    if ap:
        cmd_args.extend(["-aspect", "16:9"])

    # x264-only CABAC & Reframe
    if not x265:
        cbb = await db.get_cabac(user_id)
        cmd_args.extend(["-coder", "1" if cbb else "0"])
        rf = await db.get_reframe(user_id)
        if rf in ("4", "8", "16"):
            cmd_args.extend(["-refs", rf])

    # CRF (Compress mode boosts CRF for smaller output size)
    crf = await db.get_crf(user_id)
    if not crf:
        crf = 26
        await db.set_crf(user_id, crf=26)
    eff_crf = min(32, max(int(crf) + 4, 28)) if is_compress else int(crf)
    cmd_args.extend(["-crf", str(eff_crf)])

    # Video Filters (Resolution + Static Watermark + Hardsub + Motion Watermark)
    vf_filters = []
    if r_effective and r_effective != "OG":
        if ap and r_effective in _FIXED_ASPECT_SCALES:
            vf_filters.append(_FIXED_ASPECT_SCALES[r_effective])
        elif str(r_effective).isdigit():
            vf_filters.append(f"scale=-2:{r_effective}")

    if await db.get_watermark(user_id):
        wm_path = "VideoEncoder/utils/extras/watermark.ass"
        if os.path.isfile(wm_path):
            vf_filters.append(f"subtitles={_escape_ffmpeg_filter_path(wm_path)}")

    h = await db.get_hardsub(user_id)
    if h and os.path.isfile(subtitles_path):
        vf_filters.append(f"subtitles={_escape_ffmpeg_filter_path(subtitles_path)}")

    if await db.get_motion_watermark(user_id):
        m_opacity = await db.get_motion_opacity(user_id)
        alpha = {"50": "80", "75": "40", "100": "00"}.get(m_opacity, "80")

        motion_text = (
            (await db.get_user_watermark(user_id))
            or (await db.get_custom_watermark())
            or f"{BOT_NAME} ({BOT_HANDLE})"
        )
        ass_file = "VideoEncoder/utils/extras/watermark.ass"
        if os.path.exists(ass_file):
            with open(ass_file, "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("Title:"):
                        extracted = line.replace("Title:", "").strip()
                        if extracted:
                            motion_text = extracted
                        break

        motion_ass_content = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: MotionStyle,Arial,48,&H{alpha}FFFFFF,&H000000FF,&H{alpha}000000,&H{alpha}000000,0,0,0,0,100,100,0,0,1,2,1,2,10,10,20,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,9:59:59.99,MotionStyle,,0,0,0,Banner;10;0;50,{motion_text}
"""
        motion_ass_file = "VideoEncoder/utils/extras/motion.ass"
        with open(motion_ass_file, "w", encoding="utf-8") as f:
            f.write(motion_ass_content)
        vf_filters.append(f"subtitles={_escape_ffmpeg_filter_path(motion_ass_file)}")

    if vf_filters:
        cmd_args.extend(["-vf", ",".join(vf_filters)])

    # Metadata Watermark (ALONEKINGSTAR)
    if await db.get_metadata_w(user_id):
        meta_val = (
            (await db.get_user_metadata(user_id))
            or (await db.get_custom_metadata())
            or f"{BOT_NAME} ({BOT_HANDLE})"
        )
        cmd_args.extend(
            [
                "-metadata", f"title={meta_val}",
                "-metadata:s:v", f"title={meta_val}",
                "-metadata:s:a", f"title={meta_val}",
            ]
        )

    # Subtitles (safely handle text vs bitmap subs across MKV/MP4/AVI)
    s = await db.get_subtitles(user_id)
    subs_i = get_codec(filepath, channel="s:0")
    if subs_i and s and not h:
        sub_codec_name = subs_i[0].lower()
        if eff_container in ("MP4", "MOV", "M4V"):
            if sub_codec_name in _TEXT_SUB_CODECS:
                cmd_args.extend(["-map", "0:s?", "-c:s", "mov_text"])
        elif eff_container == "MKV":
            cmd_args.extend(["-map", "0:s?", "-c:s", "copy"])

    # Audio Settings (Compress mode converts raw/copy audio to compact AAC 128k)
    a = await db.get_audio(user_id)
    a_i = get_codec(filepath, channel="a:0")
    if a_i:
        sr = await db.get_samplerate(user_id)
        bit = await db.get_bitrate(user_id)

        if is_compress and a == "copy":
            a = "aac"
            bit = "128"
        elif is_compress and bit in ("400", "320", "256", "224", "192", "source"):
            bit = "128"

        if audio_map:
            for idx in audio_map:
                cmd_args.extend(["-map", f"0:{idx}"])
            cmd_args.extend(["-disposition:a:0", "default"])
        else:
            cmd_args.extend(["-map", "0:a?"])

        if a == "dd":
            cmd_args.extend(["-c:a", "ac3"])
        elif a == "aac":
            cmd_args.extend(["-c:a", "aac"])
        elif a == "vorbis":
            cmd_args.extend(["-c:a", "libvorbis"])
        elif a == "alac":
            cmd_args.extend(["-c:a", "alac"])
        elif a == "opus":
            cmd_args.extend(["-c:a", "libopus", "-vbr", "on"])
        else:
            cmd_args.extend(["-c:a", "copy"])

        if a in ("dd", "aac", "vorbis", "alac", "opus"):
            if sr == "44.1K":
                cmd_args.extend(["-ar", "44100"])
            elif sr == "48K":
                cmd_args.extend(["-ar", "48000"])
            if bit in ("400", "320", "256", "224", "192", "160", "128"):
                cmd_args.extend(["-b:a", f"{bit}k"])

            c = await db.get_channels(user_id)
            ch_map = {"1.0": "1", "2.0": "2", "2.1": "3", "5.1": "6", "7.1": "8"}
            if c in ch_map:
                cmd_args.extend(["-rematrix_maxval", "1.0", "-ac", ch_map[c]])

    if eff_container in ("MP4", "MOV", "M4V"):
        cmd_args.extend(["-movflags", "+faststart"])

    cmd_args.extend(["-max_muxing_queue_size", "9999", "-threads", "0"])

    # Stream structured FFmpeg progress directly via pipe:1 for instant real-time updates
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostats",
        "-progress",
        "pipe:1",
        "-y",
        "-i",
        filepath,
        *cmd_args,
        output_filepath,
    ]

    q_display = "Source" if (not r_effective or r_effective == "OG") else f"{r_effective}p"
    mode_label = "COMPRESSING" if is_compress else "ENCODING"

    stderr_log_path = os.path.join(download_dir, "ffmpeg_err.log")
    with open(stderr_log_path, "wb") as err_fp:
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=err_fp,
        )
        cancelled = await handle_progress(
            proc,
            msg,
            message,
            filepath,
            mode_label=mode_label,
            quality_label=q_display,
            codec_label=codec_label,
            pass_info=pass_info,
        )
        await proc.wait()

    e_response = ""
    if os.path.isfile(stderr_log_path):
        try:
            with open(stderr_log_path, "r", encoding="utf-8", errors="replace") as err_fp:
                e_response = err_fp.read().strip()
            if e_response:
                LOGGER.error(f"FFmpeg stderr: {e_response}")
            os.remove(stderr_log_path)
        except Exception:
            pass

    if cancelled:
        if os.path.isfile(output_filepath):
            try:
                os.remove(output_filepath)
            except OSError:
                pass
        return None

    if proc.returncode != 0 or not os.path.isfile(output_filepath) or os.path.getsize(output_filepath) == 0:
        err_lines = [ln.strip() for ln in e_response.splitlines() if ln.strip()]
        LAST_ENCODE_ERROR = err_lines[-1][:220] if err_lines else f"FFmpeg exited with code {proc.returncode}"
        LOGGER.error(f"Encoding failed (rc={proc.returncode}): {LAST_ENCODE_ERROR}")
        if os.path.isfile(output_filepath):
            try:
                os.remove(output_filepath)
            except OSError:
                pass
        return None

    return output_filepath


def get_thumbnail(in_filename, path, ttl):
    out_filename = os.path.join(path, f"{time.time()}.jpg")
    try:
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            str(ttl),
            "-i",
            in_filename,
            "-vframes",
            "1",
            "-y",
            out_filename,
        ]
        subprocess.run(command, check=True, capture_output=True)
        if os.path.isfile(out_filename):
            return out_filename
        LOGGER.warning(f"Thumbnail file not created: {out_filename}")
        return None
    except subprocess.CalledProcessError as e:
        LOGGER.warning(
            f"Thumbnail generation failed: {e.stderr.decode(errors='replace').strip() if e.stderr else e}"
        )
        return None
    except Exception as e:
        LOGGER.warning(f"Thumbnail generation failed: {e}")
        return None


def get_duration(filepath):
    try:
        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            filepath,
        ]
        output = subprocess.check_output(cmd).decode("utf-8", errors="replace").strip()
        return int(float(output))
    except Exception as e:
        LOGGER.warning(f"ffprobe duration failed: {e}, falling back to hachoir")
        try:
            metadata = extractMetadata(createParser(filepath))
            if metadata and metadata.has("duration"):
                return metadata.get("duration").seconds
        except Exception as e2:
            LOGGER.error(f"hachoir duration failed: {e2}")
    return 0


def get_width_height(filepath):
    try:
        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "csv=s=x:p=0",
            filepath,
        ]
        output = subprocess.check_output(cmd).decode("utf-8", errors="replace").strip()
        width, height = map(int, output.split("x"))
        return width, height
    except Exception as e:
        LOGGER.warning(f"ffprobe width/height failed: {e}, falling back to hachoir")
        try:
            metadata = extractMetadata(createParser(filepath))
            if metadata and metadata.has("width") and metadata.has("height"):
                return metadata.get("width"), metadata.get("height")
        except Exception as e2:
            LOGGER.error(f"hachoir width/height failed: {e2}")
    return (1280, 720)


async def media_info(saved_file_path):
    process = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-i",
        saved_file_path,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    stdout, _ = await process.communicate()
    output = stdout.decode(errors="replace").strip()
    duration = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", output)
    bitrates = re.search(r"bitrate:\s*(\d+)", output)

    if duration is not None:
        hours = int(duration.group(1))
        minutes = int(duration.group(2))
        seconds = math.floor(float(duration.group(3)))
        total_seconds = (hours * 3600) + (minutes * 60) + seconds
    else:
        total_seconds = get_duration(saved_file_path) or None

    bitrate = bitrates.group(1) if bitrates is not None else None
    return total_seconds, bitrate


def _is_cancelled(status_path: str) -> bool:
    try:
        if os.path.isfile(status_path):
            with open(status_path, "r", encoding="utf-8") as sf:
                st = json.load(sf)
            return not st.get("running", True)
    except Exception:
        pass
    return False


async def handle_progress(
    proc,
    msg,
    message,
    filepath,
    mode_label="ENCODING",
    quality_label="Source",
    codec_label="H.264",
    pass_info=None,
):
    compression_start = time.time()
    LOGGER.info(f"ffmpeg_process PID: {proc.pid}")
    status_path = os.path.join(download_dir, "status.json")

    statusMsg = {
        "running": True,
        "pid": proc.pid,
        "message": msg.id,
        "user": message.from_user.id,
    }
    with open(status_path, "w", encoding="utf-8") as f:
        json.dump(statusMsg, f, indent=2)

    total_time, _bitrate = await media_info(filepath)
    cancelled = False
    last_edit = 0.0
    block = {}

    while True:
        if _is_cancelled(status_path):
            cancelled = True
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
            break

        try:
            raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=2.0)
        except asyncio.TimeoutError:
            if proc.returncode is not None:
                break
            continue

        if not raw_line:
            break

        line = raw_line.decode("utf-8", errors="replace").strip()
        if "=" not in line:
            continue

        k, v = line.split("=", 1)
        block[k.strip()] = v.strip()

        if k.strip() != "progress":
            continue

        # Parse accurate elapsed media time (prefer out_time_us -> out_time_ms -> out_time)
        elapsed_media = 0.0
        for tk in ("out_time_us", "out_time_ms"):
            raw_t = block.get(tk, "")
            if raw_t and raw_t.lstrip("-").isdigit():
                val_us = int(raw_t)
                if val_us > 0:
                    elapsed_media = val_us / 1_000_000.0
                    break
        if elapsed_media <= 0 and block.get("out_time"):
            elapsed_media = _parse_hhmmss(block["out_time"])

        # Parse speed
        speed_val = 0.0
        raw_spd = block.get("speed", "")
        m_spd = re.search(r"(\d+(?:\.\d+)?)x", raw_spd)
        if m_spd:
            speed_val = float(m_spd.group(1))

        # Parse live output size
        raw_sz = block.get("total_size", "")
        out_size_str = humanbytes(int(raw_sz)) if raw_sz.isdigit() and int(raw_sz) > 0 else "—"

        elapsed_wall = TimeFormatter(time.time() - compression_start)

        if v.strip() == "end":
            percentage = 100.0
            eta = "0s"
        elif total_time and total_time > 0:
            percentage = max(0.0, min(99.9, (elapsed_media * 100.0) / total_time))
            if speed_val > 0 and total_time > elapsed_media:
                eta = TimeFormatter(math.floor((total_time - elapsed_media) / speed_val))
            elif elapsed_media > 0:
                wall_sec = max(0.1, time.time() - compression_start)
                eff_spd = elapsed_media / wall_sec
                eta = TimeFormatter(math.floor((total_time - elapsed_media) / eff_spd)) if eff_spd > 0 else "Calculating..."
            else:
                eta = "Calculating..."
        else:
            percentage = 0.0
            eta = "Calculating..."

        filled = max(0, min(10, math.floor(percentage / 10)))
        bar = "█" * filled + "░" * (10 - filled)
        speed_str = f"{speed_val:.2f}x" if speed_val > 0 else "—"
        hdr_pass = f" ({pass_info})" if pass_info else ""
        proc_str = TimeFormatter(elapsed_media) if elapsed_media > 0 else "0s"
        tot_str = TimeFormatter(total_time) if total_time else "Unknown"

        # Always keep /mytask and Refresh live telemetry up to date
        update_task(
            stage="Compressing" if mode_label == "COMPRESSING" else "Encoding",
            quality=f"{quality_label} • {codec_label}",
            pass_info=pass_info,
            percent=percentage,
            speed=speed_str,
            processed=proc_str,
            total=tot_str,
            out_size=out_size_str,
            elapsed=elapsed_wall,
            eta=eta,
        )

        now = time.time()
        should_edit = (v.strip() == "end") or (last_edit == 0.0) or ((now - last_edit) >= 3.5)
        if should_edit:
            last_edit = now
            stats = render_live_progress_card() or (
                f"╭── {bsc(f'🎬 {BOT_NAME} • {mode_label}{hdr_pass}')}\n"
                f"│ ▓ [{bar}] <code>{percentage:.1f}%</code>\n"
                f"│ ▸ {sc('Target')}: <code>{quality_label} • {codec_label}</code>  •  {sc('Speed')}: <code>{speed_str}</code>\n"
                f"│ ▸ {sc('Progress')}: <code>{proc_str}</code> / <code>{tot_str}</code>  •  {sc('Output')}: <code>{out_size_str}</code>\n"
                f"│ ▸ {sc('Elapsed')}: <code>{elapsed_wall}</code>  •  {sc('ETA')}: <code>{eta}</code>\n"
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
            )
            try:
                await msg.edit(
                    text=stats,
                    reply_markup=progress_buttons(),
                )
            except FloodWait as fw:
                last_edit = now + float(getattr(fw, "value", 5))
            except MessageNotModified:
                pass
            except Exception as e:
                LOGGER.debug(f"Progress edit skipped: {e}")

        block.clear()
        if v.strip() == "end":
            break

    return cancelled
