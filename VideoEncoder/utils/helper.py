import asyncio
import html
import math
import os
import re
import shutil
import time

from pyrogram.types import InlineKeyboardMarkup

from .. import (
    BOT_HANDLE,
    BOT_NAME,
    BOT_URL,
    LOGGER,
    download_dir,
    encode_dir,
    everyone,
    owner,
    sudo_users,
)
from .cmd_parser import _fmt_trim_ts, format_quality_label
from .database.access_db import db
from .display_progress import TimeFormatter, _render_standalone_bar
from .encoding import encode, extract_subs, get_last_encode_error
import json
from .task_tracker import get_active_task, progress_buttons, render_live_progress_card, update_task
from .trim_renamer import prompt_trim_rename_before_upload, upload_trim_clips_concurrent
from .ui_style import bsc, btn, sc
from .uploads import upload_worker

output = InlineKeyboardMarkup(
    [
        [
            btn(f"⚡ {BOT_NAME}", url=BOT_URL),
            btn("📢 Updates", url=BOT_URL),
        ]
    ]
)

start_but = InlineKeyboardMarkup(
    [
        [
            btn("📊 Stats", callback_data="stats"),
            btn("⚙️ Settings", callback_data="OpenSettings"),
        ],
        [
            btn(f"⚡ {BOT_NAME}", url=BOT_URL),
            btn("📢 Channel", url=BOT_URL),
        ],
    ]
)

# Matches aria2c --summary-interval progress lines for both known and unknown Content-Length:
#   [#1a2b3c 128MiB/1.2GiB(10%) CN:16 DL:45.2MiB ETA:24s]
#   [#1a2b3c 12MiB/0B CN:1 DL:3.2MiB]
_ARIA2_LINE_RE = re.compile(
    r"\[#[0-9a-fA-F]+\s+([0-9.]+[A-Za-z]*)/([0-9.]+[A-Za-z]*)(?:\((\d+)%\))?\s+CN:(\d+)\s+DL:([0-9.]+[A-Za-z]*)(?:\s+ETA:([^\]]+))?\]"
)

_ARIA2_EXIT_CODES = {
    1: "Unknown error",
    2: "Time out occurred",
    3: "Resource was not found (404)",
    4: "Max 'file not found' limit reached",
    5: "Download aborted (too slow)",
    6: "Network problem occurred",
    7: "Unfinished downloads",
    8: "Remote server did not support resume",
    9: "Not enough disk space available",
    13: "File already existed",
    16: "Could not create/truncate output file",
    17: "File I/O error occurred",
    18: "Could not create directory",
    19: "Name resolution (DNS) failed",
    22: "HTTP response header was bad or unexpected",
    23: "Too many redirects occurred",
    24: "HTTP authorization failed (401/403)",
    28: "Invalid or unrecognized aria2c option",
    29: "Remote server temporarily overloaded (503)",
}


async def check_chat(message, chat):
    """Authorize user or chat."""
    if not message or not message.chat:
        return None
    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else None

    get_sudo = (await db.get_sudo() or "").split()
    get_auth = (await db.get_chat() or "").split()

    title = None
    if user_id is not None and user_id in owner:
        title = "God"
    elif (user_id is not None and user_id in sudo_users) or chat_id in sudo_users:
        title = "Sudo"
    elif chat_id in everyone or (user_id is not None and user_id in everyone):
        title = "Auth"
    elif (user_id is not None and str(user_id) in get_sudo) or str(chat_id) in get_sudo:
        title = "Sudo"
    elif str(chat_id) in get_auth or (user_id is not None and str(user_id) in get_auth):
        title = "Auth"

    if title == "God":
        return True
    if chat != "Owner":
        if title == "Sudo":
            return True
        if chat == "Both" and title == "Auth":
            return True
    if chat == "Both":
        try:
            if await db.get_public_mode():
                return True
        except Exception:
            pass
    return None


async def handle_url(url: str, target_path: str, msg, auto_name: bool = False) -> str:
    """
    Strictly aria2c-only direct URL download engine (no browser user-agent, no fallbacks).
    When auto_name=True, target_path is a dedicated task directory and --out is omitted so aria2c
    natively fetches the real server filename via Content-Disposition / redirects.
    """
    if not shutil.which("aria2c"):
        raise RuntimeError("aria2c binary is not installed on this server.")

    abs_target = os.path.abspath(target_path)
    if auto_name:
        out_dir = abs_target
        out_name = None
        os.makedirs(out_dir, exist_ok=True)
    else:
        out_dir = os.path.dirname(abs_target)
        out_name = os.path.basename(abs_target)
        os.makedirs(out_dir, exist_ok=True)
        aria2_ctrl = abs_target + ".aria2"
        if os.path.isfile(abs_target) and not os.path.isfile(aria2_ctrl):
            try:
                os.remove(abs_target)
            except OSError:
                pass

    cmd = [
        "aria2c",
        "--max-connection-per-server=16",
        "--split=16",
        "--min-split-size=1M",
        "--file-allocation=none",
        "--continue=true",
        "--always-resume=false",
        "--allow-overwrite=true",
        "--auto-file-renaming=false",
        "--content-disposition-default-utf8=true",
        "--max-tries=5",
        "--retry-wait=3",
        "--connect-timeout=30",
        "--timeout=120",
        "--max-file-not-found=3",
        "--lowest-speed-limit=0",
        "--check-certificate=false",
        "--show-console-readout=false",
        "--summary-interval=2",
        "--human-readable=true",
        "--console-log-level=warn",
        f"--dir={out_dir}",
    ]
    if out_name:
        cmd.append(f"--out={out_name}")
    cmd.append(url)

    start_time = time.time()
    last_edit = 0.0
    err_lines = []
    detected_file = None

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )

    # Register aria2c PID in status.json so the Cancel button works during direct downloads too
    try:
        active = get_active_task() or {}
        with open(os.path.join(download_dir, "status.json"), "w", encoding="utf-8") as sf:
            json.dump(
                {
                    "running": True,
                    "pid": proc.pid,
                    "message": getattr(msg, "id", 0),
                    "user": active.get("user_id", 0),
                },
                sf,
                indent=2,
            )
    except Exception:
        pass

    while True:
        raw_line = await proc.stdout.readline()
        if not raw_line:
            break
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line:
            continue

        # Capture real server filename reported by aria2c summary ('FILE: /path/to/realname.mkv')
        if line.startswith("FILE:"):
            cand = line.split("FILE:", 1)[1].strip()
            if cand:
                detected_file = cand
                update_task(filename=os.path.basename(cand))
            continue

        m = _ARIA2_LINE_RE.search(line)
        if m:
            done_s, total_s, pct_s, cn_s, speed_s, eta_s = m.groups()
            pct = float(pct_s) if pct_s is not None else 0.0
            total_disp = total_s if total_s != "0B" else "Unknown"
            eta_str = (eta_s or ("Calculating..." if total_s != "0B" else "Unknown")).strip()
            speed_str = f"{speed_s}/s" if not speed_s.endswith("/s") else speed_s
            elapsed = TimeFormatter(time.time() - start_time)

            update_task(
                stage="Downloading (ARIA2C)",
                percent=pct,
                speed=speed_str,
                processed=done_s,
                total=total_disp,
                conns=cn_s,
                engine="ARIA2C 16x",
                elapsed=elapsed,
                eta=eta_str,
            )

            now = time.time()
            if now - last_edit >= 2.5:
                last_edit = now
                text = render_live_progress_card()
                try:
                    if text:
                        await msg.edit_text(text, reply_markup=progress_buttons())
                    else:
                        bar_txt = _render_standalone_bar(
                            "DOWNLOADING (ARIA2C)", pct, done_s, total_disp, speed_str, elapsed, eta_str
                        )
                        await msg.edit_text(bar_txt)
                except Exception:
                    pass
        elif "[ERROR]" in line or "Exception:" in line or "errorCode=" in line:
            err_lines.append(line)

    await proc.wait()

    # Resolve the exact downloaded file path
    final_path = None
    if auto_name:
        if detected_file and os.path.isfile(detected_file):
            final_path = detected_file
        elif os.path.isdir(out_dir):
            candidates = [
                os.path.join(out_dir, f)
                for f in os.listdir(out_dir)
                if not f.endswith(".aria2") and os.path.isfile(os.path.join(out_dir, f))
            ]
            if candidates:
                final_path = max(candidates, key=os.path.getsize)
    else:
        final_path = abs_target

    # Clean up any leftover .aria2 control file
    if final_path and os.path.isfile(final_path + ".aria2"):
        try:
            os.remove(final_path + ".aria2")
        except OSError:
            pass

    if proc.returncode != 0 or not final_path or not os.path.isfile(final_path) or os.path.getsize(final_path) == 0:
        code_desc = _ARIA2_EXIT_CODES.get(proc.returncode, f"exit code {proc.returncode}")
        detail = " | ".join(err_lines[-2:]) if err_lines else code_desc
        LOGGER.error(f"aria2c failed (rc={proc.returncode}): {detail}")
        raise RuntimeError(f"aria2c download failed ({code_desc}): {detail}")

    update_task(filename=os.path.basename(final_path))
    return final_path


async def handle_encode(filepath, message, msg, audio_map=None, mode="copy", qualities=None, custom_name=None, codec_override=None, task_opts=None):
    """
    Process `filepath` (lossless copy by default; encodes/compresses only when mode is
    'encode' or 'compress' via -en/-cm) for one or multiple target qualities,
    uploading each finished output to the user's destination before cleaning up.
    """
    if mode == "copy" or not qualities:
        qualities = [None]

    user_id = message.from_user.id if message.from_user else message.chat.id
    opts = task_opts or {}
    if mode != "copy" and (not opts.get("no_sub")) and (not opts.get("wr_only_source")) and await db.get_hardsub(user_id):
        subs = await extract_subs(filepath, msg, user_id)
        if not subs:
            await msg.edit(f"⚠️ {bsc('COULD NOT EXTRACT SUBTITLES FOR HARDSUBBING.')}")
            return None

    trim_list = list(opts.get("trims") or ([] if not opts.get("trim") else [opts["trim"]]))
    is_trim_task = bool(trim_list)
    trim_slots = trim_list if trim_list else [None]
    multi_trim = len(trim_slots) > 1
    total_q = len(qualities)
    total_passes = len(trim_slots) * total_q
    uploaded_results = []
    produced_trim_clips = []
    last_link = None
    mode_tag = "WATERMARK REMOVAL" if opts.get("wr_only_source") else ("LOSSLESS COPY" if mode == "copy" else ("COMPRESS" if mode == "compress" else "ENCODE"))
    trim_staging_dir = os.path.join(encode_dir, f"trim_stage_{user_id}_{int(time.time())}") if is_trim_task else None

    # Fast 3x parallel lossless trimming when multiple -trim ranges are queued in copy mode
    if is_trim_task and mode == "copy" and len(trim_slots) > 1:
        trim_sem = asyncio.Semaphore(3)
        staged_slots = [None] * len(trim_slots)
        done_cuts = 0

        async def _cut_inline_clip(c_idx: int, t_rng):
            nonlocal done_cuts
            async with trim_sem:
                t1, t2 = t_rng
                t_str = f"{_fmt_trim_ts(t1)}-{_fmt_trim_ts(t2) if t2 is not None else 'End'}"
                r_lbl = f"{_fmt_trim_ts(t1)} → {_fmt_trim_ts(t2) if t2 is not None else 'END'}"
                c_tag = f"Clip {c_idx}"
                q_lbl = f"Clip {c_idx} ({t_str}) • {format_quality_label(None, mode=mode, codec=codec_override)}"
                slot_dir = os.path.join(trim_staging_dir, f"c{c_idx:03d}")
                os.makedirs(slot_dir, exist_ok=True)
                p_opts = dict(opts)
                p_opts["trim"] = t_rng
                p_opts["clip_tag"] = c_tag
                p_opts["out_dir_override"] = slot_dir
                p_opts["silent_progress"] = True
                nf = await encode(
                    filepath,
                    message,
                    msg,
                    audio_map=audio_map,
                    mode=mode,
                    res_override=None,
                    pass_info=f"{c_idx}/{len(trim_slots)}",
                    custom_name=custom_name,
                    multi_quality=False,
                    codec_override=codec_override,
                    task_opts=p_opts,
                )
                if not nf:
                    uploaded_results.append((q_lbl, None, get_last_encode_error() or "Failed/Cancelled"))
                    return
                s_name = os.path.basename(nf)
                staged_slots[c_idx - 1] = {
                    "idx": c_idx,
                    "path": nf,
                    "name": s_name,
                    "default_name": s_name,
                    "range_lbl": r_lbl,
                    "size": os.path.getsize(nf) if os.path.isfile(nf) else 0,
                    "q_label": q_lbl,
                    "pass_info": f"{c_idx}/{len(trim_slots)}",
                    "upload_as": p_opts.get("upload_as"),
                }
                done_cuts += 1
                try:
                    await msg.edit(
                        f"✂️ {bsc(f'{BOT_NAME} • TRIMMING {min(3, len(trim_slots))} CLIPS IN PARALLEL ({done_cuts}/{len(trim_slots)} READY)...')}"
                    )
                except Exception:
                    pass

        try:
            await msg.edit(
                f"✂️ {bsc(f'{BOT_NAME} • TRIMMING {min(3, len(trim_slots))} CLIPS SIMULTANEOUSLY (0/{len(trim_slots)})...')}"
            )
        except Exception:
            pass
        await asyncio.gather(*[
            asyncio.create_task(_cut_inline_clip(ci, tr))
            for ci, tr in enumerate(trim_slots, start=1)
        ])
        produced_trim_clips.extend([c for c in staged_slots if c is not None])
        trim_slots = []

    pass_idx = 0
    for clip_idx, trim_rng in enumerate(trim_slots, start=1):
        clip_tag = f"Clip {clip_idx}" if multi_trim else ""
        clip_desc = ""
        range_lbl = ""
        if trim_rng:
            t1, t2 = trim_rng
            t_str = f"{_fmt_trim_ts(t1)}-{_fmt_trim_ts(t2) if t2 is not None else 'End'}"
            range_lbl = f"{_fmt_trim_ts(t1)} → {_fmt_trim_ts(t2) if t2 is not None else 'END'}"
            clip_desc = f"Clip {clip_idx} ({t_str})" if multi_trim else f"Trim ({t_str})"

        for q in qualities:
            pass_idx += 1
            base_q_label = format_quality_label(q, mode=mode, codec=codec_override)
            q_label = f"{clip_desc} • {base_q_label}" if clip_desc else base_q_label
            pass_info = f"{pass_idx}/{total_passes}" if total_passes > 1 else None

            pass_opts = dict(opts)
            pass_opts["trim"] = trim_rng
            if clip_tag:
                pass_opts["clip_tag"] = clip_tag

            try:
                step_hdr = f"🎬 {BOT_NAME} • {mode_tag} ({pass_idx}/{total_passes})" if total_passes > 1 else f"🎬 {BOT_NAME} • {mode_tag}"
                await msg.edit(
                    f"╭── {bsc(step_hdr)}\n"
                    f"│ ▸ {sc('Target')}: <code>{html.escape(q_label)}</code>\n"
                    f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
                )
            except Exception:
                pass

            update_task(
                stage="Remuxing (Lossless)" if mode == "copy" else ("Compressing" if mode == "compress" else "Encoding"),
                filename=custom_name or os.path.basename(filepath),
                mode=mode,
                quality=q_label,
                pass_info=pass_info,
                percent=0.0,
            )
            new_file = await encode(
                filepath,
                message,
                msg,
                audio_map=audio_map,
                mode=mode,
                res_override=q,
                pass_info=pass_info,
                custom_name=custom_name,
                multi_quality=(total_q > 1),
                codec_override=codec_override,
                task_opts=pass_opts,
            )

            if not new_file:
                err_detail = get_last_encode_error()
                err_line = f"\n▸ {sc('Reason')}: <code>{html.escape(err_detail)}</code>" if err_detail else ""
                if total_passes == 1:
                    try:
                        await msg.edit(f"❌ {bsc(f'{BOT_NAME} • {mode_tag} FAILED OR CANCELLED.')}{err_line}")
                    except Exception:
                        await message.reply(f"❌ {bsc(f'{BOT_NAME} • {mode_tag} FAILED OR CANCELLED.')}{err_line}")
                    try:
                        if filepath and os.path.isfile(filepath):
                            os.remove(filepath)
                    except Exception:
                        pass
                    return None
                uploaded_results.append((q_label, None, err_detail or "Failed/Cancelled"))
                continue

            if is_trim_task:
                # Stage clip in isolated sequence folder so clips never collide before pre-upload rename prompt
                slot_dir = os.path.join(trim_staging_dir, f"c{pass_idx:03d}")
                os.makedirs(slot_dir, exist_ok=True)
                staged_name = os.path.basename(new_file)
                staged_path = os.path.join(slot_dir, staged_name)
                shutil.move(new_file, staged_path)
                produced_trim_clips.append({
                    "idx": pass_idx,
                    "path": staged_path,
                    "name": staged_name,
                    "default_name": staged_name,
                    "range_lbl": range_lbl,
                    "size": os.path.getsize(staged_path) if os.path.isfile(staged_path) else 0,
                    "q_label": q_label,
                    "pass_info": pass_info,
                    "upload_as": pass_opts.get("upload_as"),
                })
                continue

            try:
                await msg.edit(
                    f"╭── {bsc(f'📤 {BOT_NAME} • UPLOADING ({pass_idx}/{total_passes})')}\n"
                    f"│ ▸ {sc('Item')}: <code>{html.escape(q_label)}</code>\n"
                    f"│ ▸ {sc('File')}: <code>{html.escape(os.path.basename(new_file))}</code>\n"
                    f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
                )
            except Exception:
                pass

            try:
                update_task(
                    stage="Uploading",
                    filename=os.path.basename(new_file),
                    quality=q_label,
                    pass_info=pass_info,
                    percent=0.0,
                )
                _up_as = pass_opts.get("upload_as")
                link = await upload_worker(
                    new_file,
                    message,
                    msg,
                    force_video=(_up_as == "video"),
                    force_doc=(_up_as == "doc"),
                )
                last_link = link
                uploaded_results.append((q_label, link, None))
            except Exception as e:
                LOGGER.error(f"Upload error for {q_label}: {e}")
                uploaded_results.append((q_label, None, str(e)))
            finally:
                try:
                    if new_file and os.path.isfile(new_file):
                        os.remove(new_file)
                except Exception:
                    pass

    # Clean up original source file after all passes finish
    try:
        if filepath and os.path.isfile(filepath):
            os.remove(filepath)
    except Exception:
        pass

    # For trim tasks: show numbered trimmed list & ask for custom names (with optional extension) before sequential upload
    if is_trim_task and produced_trim_clips:
        try:
            panel_ref = {"msg": msg}
            confirmed_clips = await prompt_trim_rename_before_upload(
                msg, message, produced_trim_clips, panel_ref=panel_ref
            )
            msg = panel_ref.get("msg") or msg
            if confirmed_clips is None:
                try:
                    await msg.edit(f"✖️ {bsc(f'{BOT_NAME} • TRIM UPLOAD CANCELLED.')}")
                except Exception:
                    pass
                return None

            async def _upload_one_inline_trim(seq_i, cl, clip_path, prog_cb):
                _up_as = cl.get("upload_as")
                return await upload_worker(
                    clip_path,
                    message,
                    msg,
                    force_video=(_up_as == "video"),
                    force_doc=(_up_as == "doc"),
                    progress_callback=prog_cb,
                    silent_status=True,
                )

            batch_results = await upload_trim_clips_concurrent(
                confirmed_clips,
                msg,
                _upload_one_inline_trim,
                concurrency=3,
            )
            for seq_i, cl, _fname, link, err in batch_results:
                q_lbl = cl.get("q_label") or f"Clip {seq_i}"
                if err is None:
                    last_link = link
                    uploaded_results.append((q_lbl, link, None))
                else:
                    uploaded_results.append((q_lbl, None, err))
        finally:
            if trim_staging_dir and os.path.isdir(trim_staging_dir):
                shutil.rmtree(trim_staging_dir, ignore_errors=True)

    # Render crisp completion summary
    lines = [f"╭── {bsc(f'✅ {BOT_NAME} • {mode_tag} COMPLETE!')}", "│"]
    _ok_cnt = sum(1 for _, _, _e in uploaded_results if not _e)
    _fail_cnt = len(uploaded_results) - _ok_cnt
    if len(uploaded_results) > 1:
        lines.append(f"│ ▸ {sc('Total')}: <code>{_ok_cnt}/{len(uploaded_results)}</code> {sc('uploaded')}" + (f" • <code>{_fail_cnt}</code> {sc('failed')}" if _fail_cnt else ""))
    for q_label, link, err in uploaded_results[:25]:
        if err:
            lines.append(f"│ ❌ <b>{sc(q_label)}</b>: <code>{html.escape(err[:80])}</code>")
        elif link and str(link).startswith("http"):
            lines.append(f"│ ✅ <b>{sc(q_label)}</b>: <a href='{link}'>{sc('Open File')}</a>")
        else:
            _dm_note = "Sent to your DM" if (getattr(message, "from_user", None) and getattr(message, "chat", None) and message.chat.id != message.from_user.id) else "Uploaded to your DM"
            lines.append(f"│ ✅ <b>{sc(q_label)}</b>: {sc(_dm_note)}")
    if len(uploaded_results) > 25:
        lines.append(f"│ <i>… +{len(uploaded_results) - 25} {sc('more clips delivered to your DM')}</i>")
    lines.append("│")
    lines.append(f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>")

    try:
        await msg.edit(
            "\n".join(lines),
            disable_web_page_preview=True,
            reply_markup=output,
        )
    except Exception:
        pass

    return last_link


async def handle_extract(archive):
    path = os.getcwd()
    archive = os.path.join(path, archive) if not os.path.isabs(archive) else archive
    cmd = ["./extract", archive]
    rio = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    await rio.communicate()
    if os.path.isfile(archive):
        os.remove(archive)
    return path


async def get_zip_folder(orig_path: str):
    extensions = (
        ".tar.bz2", ".tar.gz", ".bz2", ".gz", ".tar.xz", ".tar", ".tbz2", ".tgz",
        ".zip", ".7z", ".Z", ".rar", ".iso", ".wim", ".cab", ".apm", ".arj",
        ".chm", ".cpio", ".cramfs", ".deb", ".dmg", ".fat", ".hfs", ".lzh",
        ".lzma", ".lzma2", ".mbr", ".msi", ".mslz", ".nsis", ".ntfs", ".rpm",
        ".squashfs", ".udf", ".vhd", ".xar",
    )
    for ext in extensions:
        if orig_path.endswith(ext):
            return orig_path.rsplit(ext, 1)[0]
    raise IndexError("File format not supported for extraction!")


def delete_downloads():
    for directory in (encode_dir, download_dir):
        if not directory or not os.path.isdir(directory):
            continue
        for fname in os.listdir(directory):
            if fname == "thumb_cache":
                continue
            path = os.path.join(directory, fname)
            try:
                if os.path.isdir(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
            except OSError:
                pass
