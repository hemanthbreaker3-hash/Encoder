import asyncio
import json
import math
import os
import secrets
import re
import subprocess
import time

from hachoir.metadata import extractMetadata
from hachoir.parser import createParser
from pyrogram.errors import FloodWait, MessageNotModified
from pyrogram.types import InlineKeyboardMarkup

from .. import BOT_HANDLE, BOT_NAME, LOGGER, download_dir, encode_dir
from .audio_lang import is_untagged_lang, normalize_iso_lang, probe_audio_langs_async
from .cmd_parser import KNOWN_VIDEO_EXTS, resolve_wr_boxes, sanitize_filename
from .database.access_db import db
from .display_progress import TimeFormatter, humanbytes
from .task_tracker import progress_buttons, render_live_progress_card, update_task
from .ui_style import bsc, btn, sc
from .user_media_prefs import build_ffmpeg_metadata_args, resolve_user_metadata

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
    return (
        p.replace("\\", "/")
        .replace(":", "\\:")
        .replace("'", "\\'")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def _pick_primary_video_map(filepath: str) -> str:
    """Select the first real video stream (skipping embedded cover-art attached_pic streams)."""
    streams = get_media_streams(filepath)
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


def _extract_ffmpeg_error(stderr_text: str, returncode: int) -> str:
    """Extract the real root-cause lines from FFmpeg stderr (ignoring x265 info banners)."""
    lines = []
    for raw in (stderr_text or "").splitlines():
        ln = raw.strip()
        if not ln:
            continue
        if ln.startswith("x265 [info]:") or ln.startswith("x265 [warning]:"):
            continue
        lines.append(ln)
    if not lines:
        return f"FFmpeg exited with code {returncode}"
    # Keep up to the last 3 meaningful lines so root cause before 'Error initializing output stream' is preserved
    summary = " | ".join(lines[-3:])
    return summary[:320]


def _parse_hhmmss(ts: str) -> float:
    """Parse FFmpeg out_time=HH:MM:SS.ffffff into seconds."""
    m = re.match(r"(\d+):(\d+):(\d+(?:\.\d+)?)", (ts or "").strip())
    if not m:
        return 0.0
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def _apply_audio_map_args(args: list, audio_map, default_audio_lang=None, probed_audio_langs=None) -> bool:
    """
    Apply /af audio_map to FFmpeg args and automatically tag any untagged/und audio stream
    with the user's configured default_audio_lang.
    Returns True if audio streams are mapped, False if muted (-an).
    """
    def_lang = normalize_iso_lang(default_audio_lang)
    probed = probed_audio_langs or []

    if isinstance(audio_map, dict):
        if audio_map.get("mute") or not audio_map.get("tracks"):
            args.append("-an")
            return False
        tracks = audio_map["tracks"]
        for out_i, tr in enumerate(tracks):
            args.extend(["-map", f"0:{tr['map']}"])
            args.extend([f"-disposition:a:{out_i}", "default" if out_i == 0 else "0"])
            lang = (tr.get("lang") or "").strip()
            if lang and not is_untagged_lang(lang):
                args.extend([f"-metadata:s:a:{out_i}", f"language={lang}"])
            elif def_lang:
                src_a_idx = tr.get("a_idx")
                src_tag = probed[src_a_idx] if (isinstance(src_a_idx, int) and 0 <= src_a_idx < len(probed)) else ""
                if is_untagged_lang(src_tag):
                    args.extend([f"-metadata:s:a:{out_i}", f"language={def_lang}"])
            elif lang:
                args.extend([f"-metadata:s:a:{out_i}", f"language={lang}"])
            title = (tr.get("title") or "").strip()
            if title:
                args.extend([f"-metadata:s:a:{out_i}", f"title={title}"])
        return True
    if isinstance(audio_map, (list, tuple)) and audio_map:
        for out_i, idx in enumerate(audio_map):
            args.extend(["-map", f"0:{idx}"])
            args.extend([f"-disposition:a:{out_i}", "default" if out_i == 0 else "0"])
            if def_lang:
                src_tag = probed[out_i] if out_i < len(probed) else ""
                if is_untagged_lang(src_tag):
                    args.extend([f"-metadata:s:a:{out_i}", f"language={def_lang}"])
        return True
    args.extend(["-map", "0:a?"])
    if def_lang:
        for idx, tag in enumerate(probed):
            if is_untagged_lang(tag):
                args.extend([f"-metadata:s:a:{idx}", f"language={def_lang}"])
    return True


async def encode(
    filepath,
    message,
    msg,
    audio_map=None,
    mode="copy",
    res_override=None,
    pass_info=None,
    custom_name=None,
    multi_quality=False,
    codec_override=None,
    task_opts=None,
):
    global LAST_ENCODE_ERROR
    LAST_ENCODE_ERROR = ""

    os.makedirs(download_dir, exist_ok=True)
    os.makedirs(encode_dir, exist_ok=True)

    user_id = message.from_user.id if message.from_user else message.chat.id
    opts = task_opts or {}
    wr_regions = list(opts.get("wr_regions") or [])
    wr_only_source = bool(opts.get("wr_only_source") and wr_regions)
    trim_range = opts.get("trim")  # (start_sec, end_sec | None)
    crf_ov = opts.get("crf")
    preset_ov = opts.get("preset")
    ext_ov = opts.get("ext")
    no_wm_flag = bool(opts.get("no_wm"))
    no_meta_flag = bool(opts.get("no_meta"))
    no_sub_flag = bool(opts.get("no_sub"))
    mute_flag = bool(opts.get("mute"))
    clip_tag = (opts.get("clip_tag") or "").strip()
    out_dir_override = opts.get("out_dir_override")
    target_encode_dir = out_dir_override if out_dir_override else encode_dir
    if out_dir_override:
        os.makedirs(target_encode_dir, exist_ok=True)
    default_audio_lang = await db.get_default_audio_lang(user_id)
    probed_audio_langs = (await probe_audio_langs_async(filepath)) if (default_audio_lang and not mute_flag) else []

    is_compress = (mode == "compress")
    # If -wr delogo regions are active, video filtering requires an encode pass (cannot -c:v copy)
    is_copy = (mode == "copy") and not wr_regions
    ex = ext_ov if ext_ov else ((await db.get_cm_extensions(user_id)) if is_compress else (await db.get_extensions(user_id)))

    # Pre-compute trim input/duration args (works identically in copy and encode modes)
    trim_in_args = []
    trim_dur_args = []
    if trim_range:
        t_start, t_end = trim_range
        if t_start and t_start > 0:
            trim_in_args = ["-ss", f"{float(t_start):.3f}"]
        if t_end is not None and t_end > (t_start or 0):
            trim_dur_args = ["-t", f"{max(0.05, float(t_end) - float(t_start or 0)):.3f}", "-avoid_negative_ts", "make_zero"]
        elif trim_in_args:
            trim_dur_args = ["-avoid_negative_ts", "make_zero"]
    path, _extension = os.path.splitext(filepath)
    name = os.path.basename(path)

    r_effective = (
        "OG" if (is_copy or wr_only_source) else (
            res_override if res_override else (
                await db.get_cm_resolution(user_id) if is_compress else await db.get_resolution(user_id)
            )
        )
    )

    # Default container extension from user /settings
    default_ext = ".mp4" if ex == "MP4" else (".avi" if ex == "AVI" else ".mkv")

    # Apply -n custom output name STRICTLY VERBATIM (never append [720p], [720p_CM], [Compressed], [Clip], etc.)
    clean_custom = sanitize_filename(custom_name) if custom_name else ""
    if clean_custom:
        c_stem, c_ext = os.path.splitext(clean_custom)
        if c_ext.lower() in KNOWN_VIDEO_EXTS:
            out_ext = c_ext.lower()
            out_stem = c_stem or name
        else:
            in_ext_fallback = f".{ext_ov.lower()}" if ext_ov else (os.path.splitext(filepath)[1].lower() or default_ext)
            out_ext = in_ext_fallback if is_copy else default_ext
            out_stem = clean_custom
        output_filepath = os.path.join(target_encode_dir, out_stem + out_ext)
    else:
        suffix = ""
        if clip_tag:
            suffix += f"_[{clip_tag.replace(' ', '_')}]"
        if res_override and res_override != "OG":
            suffix += f"_[{res_override}p_CM]" if is_compress else f"_[{res_override}p]"
        elif is_compress:
            suffix += "_[Compressed]"
        out_ext = default_ext
        output_filepath = os.path.join(target_encode_dir, name + suffix + out_ext)

    eff_container = out_ext.lstrip(".").upper()
    subtitles_path = os.path.join(encode_dir, f"{msg.id}.ass")

    if os.path.abspath(output_filepath) == os.path.abspath(filepath):
        if clean_custom:
            # Preserve exact custom basename by placing output inside a dedicated subfolder
            sub_out_dir = os.path.join(encode_dir, f"out_{msg.id}")
            os.makedirs(sub_out_dir, exist_ok=True)
            output_filepath = os.path.join(sub_out_dir, os.path.basename(output_filepath))
        else:
            base, ext = os.path.splitext(output_filepath)
            output_filepath = f"{base}_encoded{ext}"

    if os.path.isfile(output_filepath):
        LOGGER.warning(f'"{output_filepath}": file already exists, overwriting.')
    else:
        LOGGER.info(f"{'Compressing' if is_compress else 'Encoding'} ({r_effective}): {filepath} -> {output_filepath}")

    # 100% Lossless Stream-Copy Mode (when NO -en / -cm / -h.264 / -h.265 / -wr flag was used)
    if is_copy:
        in_ext = f".{ext_ov.lower()}" if ext_ov else (os.path.splitext(filepath)[1].lower() or ".mkv")
        if not clean_custom:
            _c_suf = f"_[{clip_tag.replace(' ', '_')}]" if clip_tag else ""
            output_filepath = os.path.join(target_encode_dir, name + _c_suf + in_ext)
            if os.path.abspath(output_filepath) == os.path.abspath(filepath):
                output_filepath = os.path.join(target_encode_dir, f"{name}_remux{in_ext}")
        primary_copy_v_map = _pick_primary_video_map(filepath)
        silent_progress = bool(opts.get("silent_progress"))

        def _build_copy_args(include_subs: bool):
            c_args = ["-map", primary_copy_v_map, "-map_chapters", "0", "-map_metadata", "0"]
            if mute_flag:
                c_args.append("-an")
                has_aud = False
            else:
                has_aud = _apply_audio_map_args(c_args, audio_map, default_audio_lang=default_audio_lang, probed_audio_langs=probed_audio_langs)
            if no_sub_flag or not include_subs:
                c_args.append("-sn")
            else:
                c_args.extend(["-map", "0:s?"])
            c_args.extend(["-c", "copy", *trim_dur_args, "-max_interleave_delta", "0", "-ignore_unknown"])
            if output_filepath.lower().endswith((".mp4", ".mov", ".m4v")):
                c_args.extend(["-movflags", "+faststart"])
            return c_args, has_aud

        copy_args, _has_copy_audio = _build_copy_args(include_subs=True)
        copy_meta_val = await resolve_user_metadata(user_id, no_meta=no_meta_flag)
        meta_tail = build_ffmpeg_metadata_args(
            copy_meta_val,
            include_video=True,
            include_audio=(not isinstance(audio_map, dict) and _has_copy_audio),
            include_subs=(not no_sub_flag),
            is_mp4=output_filepath.lower().endswith((".mp4", ".mov", ".m4v")),
        )

        async def _run_copy_once(c_args):
            cmd = [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostats",
                "-progress", "pipe:1", "-y", *trim_in_args, "-i", filepath, *c_args, *meta_tail, output_filepath,
            ]
            err_log = os.path.join(download_dir, f"ffmpeg_err_{msg.id}_{secrets.token_hex(3)}.log")
            with open(err_log, "wb") as err_fp:
                p_sub = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=err_fp)
                if silent_progress:
                    await p_sub.communicate()
                    was_cancel = False
                else:
                    was_cancel = await handle_progress(
                        p_sub, msg, message, filepath,
                        mode_label="REMUXING (LOSSLESS)", quality_label="Source", codec_label="COPY", pass_info=pass_info,
                    )
                    await p_sub.wait()
            err_txt = ""
            if os.path.isfile(err_log):
                try:
                    with open(err_log, "r", encoding="utf-8", errors="replace") as fp_e:
                        err_txt = fp_e.read().strip()
                    os.remove(err_log)
                except OSError:
                    pass
            return p_sub.returncode, was_cancel, err_txt

        rc, cancelled, copy_err = await _run_copy_once(copy_args)
        if not cancelled and (rc != 0 or not os.path.isfile(output_filepath) or os.path.getsize(output_filepath) == 0):
            # Retry without subtitle copy if container (e.g. MP4) rejects MKV/ASS/PGS subtitle streams
            if not no_sub_flag and output_filepath.lower().endswith((".mp4", ".mov", ".m4v")):
                if os.path.isfile(output_filepath):
                    try: os.remove(output_filepath)
                    except OSError: pass
                copy_args_nosub, _ = _build_copy_args(include_subs=False)
                rc, cancelled, copy_err = await _run_copy_once(copy_args_nosub)

        if cancelled:
            if os.path.isfile(output_filepath):
                try: os.remove(output_filepath)
                except OSError: pass
            return None
        if rc == 0 and os.path.isfile(output_filepath) and os.path.getsize(output_filepath) > 0:
            return output_filepath
        if trim_range:
            if os.path.isfile(output_filepath):
                try: os.remove(output_filepath)
                except OSError: pass
            LAST_ENCODE_ERROR = _extract_ffmpeg_error(copy_err, rc) if copy_err else "FFmpeg lossless trim failed."
            LOGGER.warning(f"Lossless trim failed (rc={rc}): {copy_err[-300:]}")
            return None
        import shutil
        shutil.copy2(filepath, output_filepath)
        return output_filepath

    # Normalize resolution (strip trailing 'p'/'P' so '720p' -> '720')
    r_num = str(r_effective or "OG").strip()
    if r_num.upper() != "OG":
        r_num = r_num.rstrip("pP").strip() or "OG"
    else:
        r_num = "OG"

    # Video Codec & Bits (-h.264 / -h.265 override takes priority over /settings & -cm default)
    if codec_override == "h265":
        x265 = True
    elif codec_override == "h264":
        x265 = False
    else:
        x265 = (await db.get_cm_hevc(user_id)) if is_compress else (await db.get_hevc(user_id))
    b_10bit = (await db.get_cm_bits(user_id)) if is_compress else (await db.get_bits(user_id))
    codec_label = "H.265" if x265 else "H.264"

    # Prevent HEVC + AVI container muxer failures by switching output to MKV
    if x265 and eff_container == "AVI":
        output_filepath = os.path.splitext(output_filepath)[0] + ".mkv"
        eff_container = "MKV"

    # Pick the primary non-cover-art video stream (fixes Error initializing output stream 0:0 on cover-art files)
    primary_v_map = _pick_primary_video_map(filepath)

    # Preset (supports both Encode & Compress preset keys)
    p = (await db.get_cm_preset(user_id)) if is_compress else (await db.get_preset(user_id))
    preset_map = {
        "uf": "ultrafast",
        "sf": "superfast",
        "vf": "veryfast",
        "f": "fast",
        "ft": "fast",
        "m": "medium",
        "md": "medium",
        "s": "slow",
        "sl": "slow",
    }
    chosen_preset = preset_ov if preset_ov else preset_map.get(p, "veryfast" if is_compress else "superfast")

    # CRF (Encode & Compress each use their own dedicated /settings CRF, clamped 0..51)
    if is_compress:
        eff_crf = int(await db.get_cm_crf(user_id) or 28)
    else:
        crf = await db.get_crf(user_id)
        if not crf:
            crf = 22
            await db.set_crf(user_id, crf=22)
        eff_crf = int(crf)
    if crf_ov is not None:
        eff_crf = int(crf_ov)
    eff_crf = max(0, min(51, eff_crf))

    # Shared metadata / audio / subtitle lookups
    meta_val = await resolve_user_metadata(user_id, no_meta=no_meta_flag)
    meta_on = bool(meta_val)
    s_copy = False if no_sub_flag else (await db.get_subtitles(user_id))
    h = False if (is_compress or no_sub_flag or wr_only_source) else (await db.get_hardsub(user_id))
    subs_i = get_codec(filepath, channel="s:0")
    a = "copy" if wr_only_source else ((await db.get_cm_audio(user_id)) if is_compress else (await db.get_audio(user_id)))

    # Resolve -wr delogo pixel boxes against original source dimensions (before any scaling)
    wr_boxes = []
    if wr_regions:
        src_w, src_h = get_width_height(filepath)
        wr_boxes = resolve_wr_boxes(wr_regions, src_w, src_h)
    a_i = get_codec(filepath, channel="a:0")
    bit = (await db.get_cm_bitrate(user_id)) if is_compress else (await db.get_bitrate(user_id))
    sr = "source" if is_compress else (await db.get_samplerate(user_id))
    ch_pref = "source" if is_compress else (await db.get_channels(user_id))
    ap = False if is_compress else (await db.get_aspect(user_id))

    motion_ass_file = None

    def _build_cmd_args(safe_fallback: bool = False):
        nonlocal motion_ass_file
        args = ["-map", primary_v_map, "-map_chapters", "0", "-map_metadata", "0"]

        use_10bit = (x265 and b_10bit and not safe_fallback)
        target_pix = "yuv420p10le" if use_10bit else "yuv420p"

        if x265:
            args.extend(["-c:v", "libx265", "-pix_fmt", target_pix])
            if eff_container in ("MP4", "MOV", "M4V"):
                args.extend(["-tag:v", "hvc1"])
        else:
            args.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p"])

        args.extend(["-preset", chosen_preset, "-crf", str(eff_crf)])

        if not safe_fallback and not is_compress:
            # Frame Rate (Encode Settings only)
            fr_val = fr_setting
            fr_map = {
                "ntsc": "ntsc",
                "pal": "pal",
                "film": "film",
                "23.976": "24000/1001",
                "30": "30",
                "60": "60",
            }
            if fr_val in fr_map:
                args.extend(["-r", fr_map[fr_val]])

            # Tune (libx264 only)
            if not x265:
                args.extend(["-tune", "animation" if tune_setting else "film"])

            # Aspect Ratio
            if ap:
                args.extend(["-aspect", "16:9"])

            # x264-only CABAC & Reframe
            if not x265:
                args.extend(["-coder", "1" if cabac_setting else "0"])
                if reframe_setting in ("4", "8", "16"):
                    args.extend(["-refs", reframe_setting])

        # Video Filters (Delogo FIRST on original resolution + Scale + Optional Watermarks/Hardsub + PixFmt)
        vf = []
        for (dx, dy, dw, dh) in wr_boxes:
            vf.append(f"delogo=x={dx}:y={dy}:w={dw}:h={dh}")
        if r_num and r_num != "OG":
            if ap and r_num in _FIXED_ASPECT_SCALES and not safe_fallback:
                vf.append(_FIXED_ASPECT_SCALES[r_num])
            elif r_num.isdigit():
                vf.append(f"scale=-2:{r_num}")
            else:
                vf.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
        else:
            vf.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")

        if not safe_fallback:
            if wm_static_on:
                wm_path = "VideoEncoder/utils/extras/watermark.ass"
                if os.path.isfile(wm_path):
                    vf.append(f"subtitles=filename='{_escape_ffmpeg_filter_path(wm_path)}'")

            if h and os.path.isfile(subtitles_path):
                vf.append(f"subtitles=filename='{_escape_ffmpeg_filter_path(subtitles_path)}'")

            if wm_motion_on:
                alpha = {"50": "80", "75": "40", "100": "00"}.get(motion_op, "80")
                motion_ass_content = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: MotionStyle,DejaVu Sans,48,&H{alpha}FFFFFF,&H000000FF,&H{alpha}000000,&H{alpha}000000,0,0,0,0,100,100,0,0,1,2,1,2,10,10,20,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,9:59:59.99,MotionStyle,,0,0,0,Banner;10;0;50,{motion_text_val}
"""
                motion_ass_file = os.path.join(encode_dir, f"motion_{msg.id}.ass")
                with open(motion_ass_file, "w", encoding="utf-8") as mf:
                    mf.write(motion_ass_content)
                vf.append(f"subtitles=filename='{_escape_ffmpeg_filter_path(motion_ass_file)}'")

        vf.append(f"format={target_pix}")
        args.extend(["-vf", ",".join(vf)])

        # Metadata Watermark (ALONEKINGSTAR)
        if meta_on and meta_val:
            args.extend(
                build_ffmpeg_metadata_args(
                    meta_val,
                    include_video=True,
                    include_audio=(not isinstance(audio_map, dict)),
                    include_subs=(not no_sub_flag),
                    is_mp4=(eff_container in ("MP4", "MOV", "M4V")),
                )
            )

        # Subtitles (safely handle text vs bitmap subs across MKV/MP4/AVI)
        if no_sub_flag:
            args.append("-sn")
        elif subs_i and s_copy and not h:
            sub_codec_name = subs_i[0].lower()
            if eff_container in ("MP4", "MOV", "M4V"):
                if sub_codec_name in _TEXT_SUB_CODECS and not safe_fallback:
                    args.extend(["-map", "0:s?", "-c:s", "mov_text"])
            elif eff_container == "MKV":
                args.extend(["-map", "0:s?", "-c:s", "copy"])

        # Audio Settings (Separate Encode Audio vs Compress Audio Settings)
        if mute_flag:
            args.append("-an")
            _keep_enc_audio = False
        elif a_i:
            _keep_enc_audio = _apply_audio_map_args(args, audio_map, default_audio_lang=default_audio_lang, probed_audio_langs=probed_audio_langs)
        else:
            _keep_enc_audio = False
        if _keep_enc_audio:

            if safe_fallback:
                if a == "copy":
                    args.extend(["-c:a", "copy"])
                else:
                    args.extend(["-c:a", "aac", "-b:a", "128k"])
            else:
                if a == "dd":
                    args.extend(["-c:a", "ac3"])
                elif a == "aac":
                    args.extend(["-c:a", "aac"])
                elif a == "vorbis":
                    args.extend(["-c:a", "libvorbis"])
                elif a == "alac":
                    args.extend(["-c:a", "alac"])
                elif a in ("opus", "libopus"):
                    args.extend(["-c:a", "libopus", "-vbr", "on"])
                else:
                    args.extend(["-c:a", "copy"])

                if a in ("dd", "aac", "vorbis", "alac", "opus", "libopus"):
                    if sr == "44.1K":
                        args.extend(["-ar", "44100"])
                    elif sr == "48K":
                        args.extend(["-ar", "48000"])
                    if a != "alac" and str(bit) in ("400", "320", "256", "224", "192", "160", "128", "96", "64"):
                        args.extend(["-b:a", f"{bit}k"])

                    ch_map = {"1.0": "1", "2.0": "2", "2.1": "3", "5.1": "6", "7.1": "8"}
                    if ch_pref in ch_map:
                        args.extend(["-rematrix_maxval", "1.0", "-ac", ch_map[ch_pref]])

        if eff_container in ("MP4", "MOV", "M4V"):
            args.extend(["-movflags", "+faststart"])

        args.extend([
            "-max_muxing_queue_size", "9999",
            "-max_interleave_delta", "0",
            "-ignore_unknown",
            "-threads", "0",
        ])
        return args

    # Fetch Encode-only & watermark settings once
    fr_setting = "source" if is_compress else (await db.get_frame(user_id))
    tune_setting = False if is_compress else (await db.get_tune(user_id))
    cabac_setting = False if is_compress else (await db.get_cabac(user_id))
    reframe_setting = "pass" if is_compress else (await db.get_reframe(user_id))
    wm_static_on = False if (no_wm_flag or wr_only_source) else (await db.get_watermark(user_id))
    wm_motion_on = False if (no_wm_flag or wr_only_source) else (await db.get_motion_watermark(user_id))
    motion_op = (await db.get_motion_opacity(user_id)) if wm_motion_on else "50"
    motion_text_val = f"{BOT_NAME} ({BOT_HANDLE})"
    if wm_motion_on:
        motion_text_val = (
            (await db.get_user_watermark(user_id))
            or (await db.get_custom_watermark())
            or f"{BOT_NAME} ({BOT_HANDLE})"
        )

    q_display = "Source" if (not r_num or r_num == "OG") else f"{r_num}p"
    mode_label = "REMOVING WATERMARK" if wr_only_source else ("COMPRESSING" if is_compress else "ENCODING")
    stderr_log_path = os.path.join(download_dir, f"ffmpeg_err_{msg.id}_{secrets.token_hex(3)}.log")

    async def _run_ffmpeg_pass(args_list, pass_mode_label):
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostats",
            "-progress", "pipe:1", "-y", *trim_in_args, "-i", filepath,
            *trim_dur_args, *args_list, output_filepath,
        ]
        with open(stderr_log_path, "wb") as err_fp:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=err_fp,
            )
            was_cancelled = await handle_progress(
                proc, msg, message, filepath,
                mode_label=pass_mode_label,
                quality_label=q_display,
                codec_label=codec_label,
                pass_info=pass_info,
            )
            await proc.wait()
        err_text = ""
        if os.path.isfile(stderr_log_path):
            try:
                with open(stderr_log_path, "r", encoding="utf-8", errors="replace") as err_fp:
                    err_text = err_fp.read().strip()
                os.remove(stderr_log_path)
            except Exception:
                pass
        return proc.returncode, was_cancelled, err_text

    rc, cancelled, e_response = await _run_ffmpeg_pass(_build_cmd_args(safe_fallback=False), mode_label)

    # Automatic Safe-Retry Fallback if primary FFmpeg pass fails (e.g., Error initializing output stream 0:0)
    if not cancelled and (rc != 0 or not os.path.isfile(output_filepath) or os.path.getsize(output_filepath) == 0):
        if e_response:
            LOGGER.warning(f"Primary {mode_label} failed (rc={rc}): {e_response}")
        if os.path.isfile(output_filepath):
            try:
                os.remove(output_filepath)
            except OSError:
                pass
        LOGGER.info(f"Retrying {mode_label} with universal safe profile for {filepath}")
        rc, cancelled, e_response_fb = await _run_ffmpeg_pass(
            _build_cmd_args(safe_fallback=True),
            f"{mode_label} (SAFE)",
        )
        if e_response_fb:
            e_response = e_response_fb

    if motion_ass_file and os.path.isfile(motion_ass_file):
        try:
            os.remove(motion_ass_file)
        except OSError:
            pass

    if cancelled:
        if os.path.isfile(output_filepath):
            try:
                os.remove(output_filepath)
            except OSError:
                pass
        return None

    if rc != 0 or not os.path.isfile(output_filepath) or os.path.getsize(output_filepath) == 0:
        if e_response:
            LOGGER.error(f"FFmpeg stderr: {e_response}")
        LAST_ENCODE_ERROR = _extract_ffmpeg_error(e_response, rc)
        LOGGER.error(f"Encoding failed (rc={rc}): {LAST_ENCODE_ERROR}")
        if os.path.isfile(output_filepath):
            try:
                os.remove(output_filepath)
            except OSError:
                pass
        return None

    return output_filepath


def get_thumbnail(in_filename, path, ttl):
    out_filename = os.path.join(path, f"{int(time.time())}_{secrets.token_hex(4)}.jpg")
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
            "-vf",
            "scale='min(320,iw)':'min(320,ih)':force_original_aspect_ratio=decrease",
            "-vframes",
            "1",
            "-q:v",
            "4",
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
