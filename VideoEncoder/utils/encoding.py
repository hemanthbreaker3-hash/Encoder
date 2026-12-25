import asyncio
import json
import math
import os
import re
import subprocess
import time

from hachoir.metadata import extractMetadata
from hachoir.parser import createParser
from pyrogram.types import InlineKeyboardMarkup

from .. import BOT_HANDLE, BOT_NAME, LOGGER, download_dir, encode_dir
from .database.access_db import db
from .display_progress import TimeFormatter
from .cmd_parser import KNOWN_VIDEO_EXTS, sanitize_filename
from .task_tracker import update_task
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
):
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

    # Effective container for subtitle muxing
    eff_container = out_ext.lstrip(".").upper()

    subtitles_path = os.path.join(encode_dir, f"{msg.id}.ass")
    progress_file = os.path.join(download_dir, "process.txt")
    with open(progress_file, "w", encoding="utf-8"):
        pass

    if os.path.abspath(output_filepath) == os.path.abspath(filepath):
        base, ext = os.path.splitext(output_filepath)
        output_filepath = f"{base}_encoded{ext}"

    if os.path.isfile(output_filepath):
        LOGGER.warning(f'"{output_filepath}": file already exists, overwriting.')
    else:
        LOGGER.info(f"{'Compressing' if is_compress else 'Encoding'} ({r_effective}): {filepath}")

    # Video Codec & Bits (Compress mode uses HEVC libx265 for stronger size reduction)
    x265 = True if is_compress else await db.get_hevc(user_id)
    b_10bit = await db.get_bits(user_id)
    video_i = get_codec(filepath, channel="v:0")
    cmd_args = []

    if video_i:
        if x265:
            cmd_args.extend(["-c:v", "libx265"])
            if b_10bit:
                cmd_args.extend(["-pix_fmt", "yuv420p10le", "-profile:v", "main10"])
            else:
                cmd_args.extend(["-pix_fmt", "yuv420p", "-profile:v", "main"])
        else:
            cmd_args.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p", "-profile:v", "main"])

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

        # Tune (libx265 does NOT support '-tune film')
        tune = await db.get_tune(user_id)
        if tune:
            cmd_args.extend(["-tune", "animation"])
        elif not x265:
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

        cmd_args.extend(["-map", "0:v?", "-map_chapters", "0", "-map_metadata", "0"])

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

            motion_text = (await db.get_user_watermark(user_id)) or (await db.get_custom_watermark()) or f"{BOT_NAME} ({BOT_HANDLE})"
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
        meta_val = (await db.get_user_metadata(user_id)) or (await db.get_custom_metadata()) or f"{BOT_NAME} ({BOT_HANDLE})"
        cmd_args.extend(
            [
                "-metadata", f"title={meta_val}",
                "-metadata:s:v", f"title={meta_val}",
                "-metadata:s:a", f"title={meta_val}",
            ]
        )

    # Copy Subtitles
    h = await db.get_hardsub(user_id)
    s = await db.get_subtitles(user_id)
    subs_i = get_codec(filepath, channel="s:0")
    if subs_i and s and not h:
        if eff_container in ("MP4", "MOV", "M4V"):
            cmd_args.extend(["-c:s", "mov_text", "-map", "0:s?"])
        elif eff_container not in ("AVI", "FLV", "WEBM"):
            cmd_args.extend(["-c:s", "copy", "-c:t", "copy", "-map", "0:t?", "-map", "0:s?"])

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

        if audio_map:
            for idx in audio_map:
                cmd_args.extend(["-map", f"0:{idx}"])
            cmd_args.extend(["-disposition:a:0", "default"])
        else:
            cmd_args.extend(["-map", "0:a?"])

    cmd_args.extend(["-threads", "8"])

    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-progress",
        progress_file,
        "-hwaccel",
        "auto",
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
            stdout=asyncio.subprocess.DEVNULL,
            stderr=err_fp,
        )
        cancelled = await handle_progress(
            proc,
            msg,
            message,
            filepath,
            mode_label=mode_label,
            quality_label=q_display,
            pass_info=pass_info,
        )
        await proc.wait()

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

    if not os.path.isfile(output_filepath) or os.path.getsize(output_filepath) == 0:
        LOGGER.error(f"Encoding failed: {output_filepath} not created or is 0 bytes.")
        if os.path.isfile(output_filepath):
            os.remove(output_filepath)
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


async def handle_progress(
    proc,
    msg,
    message,
    filepath,
    mode_label="ENCODING",
    quality_label="Source",
    pass_info=None,
):
    compression_start = time.time()
    LOGGER.info(f"ffmpeg_process PID: {proc.pid}")
    status_path = os.path.join(download_dir, "status.json")
    progress_path = os.path.join(download_dir, "process.txt")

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

    while proc.returncode is None:
        await asyncio.sleep(5)

        # Check cancellation flag in status.json
        try:
            if os.path.isfile(status_path):
                with open(status_path, "r", encoding="utf-8") as sf:
                    st = json.load(sf)
                if not st.get("running", True):
                    cancelled = True
                    try:
                        proc.terminate()
                    except ProcessLookupError:
                        pass
                    break
        except Exception:
            pass

        if not os.path.isfile(progress_path):
            if proc.returncode is not None:
                break
            continue

        try:
            with open(progress_path, "r", encoding="utf-8", errors="replace") as file:
                text = file.read()
        except FileNotFoundError:
            break

        time_in_us = re.findall(r"out_time_ms=(\d+)", text)
        progress_flags = re.findall(r"progress=(\w+)", text)
        speeds = re.findall(r"speed=\s*(\d+\.?\d*)x", text)

        if progress_flags and progress_flags[-1] == "end":
            break

        speed_val = float(speeds[-1]) if speeds else 0.0
        elapsed_media = (int(time_in_us[-1]) / 1_000_000) if time_in_us else 0.0
        elapsed_wall = TimeFormatter(time.time() - compression_start)

        if total_time and total_time > 0:
            percentage = max(0.0, min(100.0, (elapsed_media * 100.0) / total_time))
            if speed_val > 0 and total_time > elapsed_media:
                eta = TimeFormatter(math.floor((total_time - elapsed_media) / speed_val))
            else:
                eta = "Calculating..."
        else:
            percentage = 0.0
            eta = "Calculating..."

        filled = max(0, min(10, math.floor(percentage / 10)))
        bar = "█" * filled + "░" * (10 - filled)
        speed_str = f"{speed_val:.2f}x" if speed_val > 0 else "—"
        hdr_pass = f" ({pass_info})" if pass_info else ""

        update_task(
            stage="Compressing" if mode_label == "COMPRESSING" else "Encoding",
            quality=quality_label,
            pass_info=pass_info,
            percent=percentage,
            speed=speed_str,
            processed=TimeFormatter(elapsed_media) if elapsed_media > 0 else "0s",
            total=TimeFormatter(total_time) if total_time else "Unknown",
            elapsed=elapsed_wall,
            eta=eta,
        )

        stats = (
            f"╭── {bsc(f'🎬 {BOT_NAME} • {mode_label}{hdr_pass}')}\n"
            f"│ [{bar}] <code>{percentage:.1f}%</code>\n"
            f"│ ▸ {sc('Quality')}: <code>{quality_label}</code>  •  {sc('Speed')}: <code>{speed_str}</code>\n"
            f"│ ▸ {sc('Elapsed')}: <code>{elapsed_wall}</code>  •  {sc('ETA')}: <code>{eta}</code>\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )
        try:
            await msg.edit(
                text=stats,
                reply_markup=InlineKeyboardMarkup(
                    [
                        [
                            btn("🛑 Cancel", callback_data="cancel"),
                            btn("📊 Stats", callback_data="stats"),
                        ]
                    ]
                ),
            )
        except Exception:
            pass

    return cancelled
