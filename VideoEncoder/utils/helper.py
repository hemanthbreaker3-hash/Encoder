import asyncio
import html
import math
import os
import re
import shutil
import time
from urllib.parse import unquote

import httpx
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
from .cmd_parser import format_quality_label
from .database.access_db import db
from .display_progress import TimeFormatter, humanbytes
from .encoding import encode, extract_subs
from .task_tracker import update_task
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

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive",
}

_ARIA2_LINE_RE = re.compile(
    r"\[#[0-9a-fA-F]+\s+([0-9.]+[A-Za-z]*)/([0-9.]+[A-Za-z]*)\((\d+)%\)\s+CN:(\d+)\s+DL:([0-9.]+[A-Za-z]*)(?:\s+ETA:([^\]]+))?\]"
)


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


def _extract_cd_filename(content_disposition: str):
    """Extract filename from Content-Disposition header if present."""
    if not content_disposition:
        return None
    m_star = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')?([^;\r\n]+)", content_disposition)
    if m_star:
        name = unquote(m_star.group(1).strip().strip('"').strip("'"))
        if name:
            return os.path.basename(name)
    m = re.search(r'filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;\r\n]+)', content_disposition)
    if m:
        name = (m.group(1) or m.group(2) or "").strip().strip('"').strip("'")
        if name:
            return os.path.basename(name)
    return None


async def _edit_dl_progress(msg, downloaded: int, total: int, start_time: float, engine: str = "ARIA2C"):
    elapsed = max(0.001, time.time() - start_time)
    speed = downloaded / elapsed
    if total > 0:
        pct = min(100.0, (downloaded * 100.0) / total)
        eta = TimeFormatter((total - downloaded) / speed) if speed > 0 else "Calculating..."
    else:
        pct = 0.0
        eta = "Unknown"

    filled = max(0, min(10, math.floor(pct / 10)))
    bar = "█" * filled + "░" * (10 - filled)
    total_str = humanbytes(total) if total > 0 else "Unknown"
    update_task(
        stage=f"Downloading ({engine})",
        percent=pct,
        speed=f"{humanbytes(speed)}/s",
        processed=humanbytes(downloaded),
        total=total_str,
        elapsed=TimeFormatter(elapsed),
        eta=eta,
    )
    text = (
        f"╭── {bsc(f'📥 {BOT_NAME} • DOWNLOADING URL')}\n"
        f"│ [{bar}] <code>{pct:.1f}%</code>\n"
        f"│ ▸ {sc('Done')}: <code>{humanbytes(downloaded)}</code> / <code>{total_str}</code>\n"
        f"│ ▸ {sc('Speed')}: <code>{humanbytes(speed)}/s</code>  •  {sc('ETA')}: <code>{eta}</code>\n"
        f"│ ▸ {sc('Engine')}: <code>{engine}</code>\n"
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
    )
    try:
        await msg.edit_text(text)
    except Exception:
        pass


async def _aria2c_download(url: str, filepath: str, msg) -> str:
    """High-speed 16-connection aria2c direct download engine with live progress parsing."""
    out_dir = os.path.dirname(os.path.abspath(filepath))
    out_name = os.path.basename(filepath)
    os.makedirs(out_dir, exist_ok=True)
    aria2_ctrl = filepath + ".aria2"

    cmd = [
        "aria2c",
        "-x", "16",
        "-s", "16",
        "-k", "1M",
        "--file-allocation=none",
        "--continue=true",
        "--max-tries=5",
        "--retry-wait=3",
        "--connect-timeout=30",
        "--timeout=120",
        "--max-file-not-found=3",
        "--allow-overwrite=true",
        "--auto-file-renaming=false",
        "--check-certificate=false",
        "--summary-interval=2",
        "--console-log-level=warn",
        f"--user-agent={_BROWSER_HEADERS['User-Agent']}",
        "-d", out_dir,
        "-o", out_name,
        url,
    ]

    start_time = time.time()
    last_edit = 0.0
    err_lines = []

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )

    while True:
        raw_line = await proc.stdout.readline()
        if not raw_line:
            break
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line:
            continue

        m = _ARIA2_LINE_RE.search(line)
        if m:
            done_s, total_s, pct_s, cn_s, speed_s, eta_s = m.groups()
            pct = float(pct_s)
            eta_str = (eta_s or "Calculating...").strip()
            speed_str = f"{speed_s}/s" if not speed_s.endswith("/s") else speed_s
            elapsed = TimeFormatter(time.time() - start_time)
            update_task(
                stage="Downloading (ARIA2C)",
                percent=pct,
                speed=speed_str,
                processed=done_s,
                total=total_s,
                elapsed=elapsed,
                eta=eta_str,
            )
            now = time.time()
            if now - last_edit >= 4.0:
                last_edit = now
                filled = max(0, min(10, math.floor(pct / 10)))
                bar = "█" * filled + "░" * (10 - filled)
                text = (
                    f"╭── {bsc(f'⚡ {BOT_NAME} • FAST DOWNLOAD (ARIA2C)')}\n"
                    f"│ [{bar}] <code>{pct:.1f}%</code>\n"
                    f"│ ▸ {sc('Done')}: <code>{done_s}</code> / <code>{total_s}</code>  •  {sc('Conns')}: <code>{cn_s}</code>\n"
                    f"│ ▸ {sc('Speed')}: <code>{speed_str}</code>  •  {sc('ETA')}: <code>{eta_str}</code>\n"
                    f"│ ▸ {sc('Engine')}: <code>ARIA2C 16x</code>\n"
                    f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
                )
                try:
                    await msg.edit_text(text)
                except Exception:
                    pass
        elif "ERROR" in line or "Exception" in line or "status=" in line:
            err_lines.append(line)

    await proc.wait()

    if os.path.isfile(aria2_ctrl):
        try:
            os.remove(aria2_ctrl)
        except OSError:
            pass

    if proc.returncode != 0 or not os.path.isfile(filepath) or os.path.getsize(filepath) == 0:
        err_msg = " | ".join(err_lines[-2:]) if err_lines else f"aria2c exit {proc.returncode}"
        raise RuntimeError(err_msg)

    return filepath


async def _httpx_download(url: str, filepath: str, msg) -> str:
    """Async streaming httpx fallback with Range resume retries."""
    os.makedirs(os.path.dirname(filepath) or ".", exist_ok=True)
    max_retries = 4
    timeout = httpx.Timeout(connect=30.0, read=120.0, write=60.0, pool=30.0)
    downloaded = 0
    total_size = 0
    start_time = time.time()
    last_edit = 0.0
    last_error = None

    for attempt in range(1, max_retries + 1):
        try:
            headers = dict(_BROWSER_HEADERS)
            file_mode = "wb"
            if downloaded > 0 and os.path.isfile(filepath):
                headers["Range"] = f"bytes={downloaded}-"
                file_mode = "ab"
            else:
                downloaded = 0

            async with httpx.AsyncClient(
                follow_redirects=True,
                timeout=timeout,
                verify=False,
                http2=False,
            ) as client:
                async with client.stream("GET", url, headers=headers) as resp:
                    if resp.status_code == 416 and downloaded > 0 and os.path.isfile(filepath):
                        return filepath
                    if resp.status_code >= 400:
                        raise RuntimeError(f"HTTP {resp.status_code} {resp.reason_phrase}")

                    if resp.status_code == 200 and downloaded > 0:
                        downloaded = 0
                        file_mode = "wb"

                    cl = resp.headers.get("content-length")
                    if cl and cl.isdigit():
                        total_size = downloaded + int(cl) if resp.status_code == 206 else int(cl)

                    if attempt == 1 and downloaded == 0:
                        cd_name = _extract_cd_filename(resp.headers.get("content-disposition", ""))
                        if cd_name and not os.path.splitext(filepath)[1]:
                            safe_cd = re.sub(r'[\\/*?:"<>|]', "_", cd_name)
                            filepath = os.path.join(os.path.dirname(filepath), safe_cd)

                    with open(filepath, file_mode) as fp:
                        async for chunk in resp.aiter_bytes(chunk_size=1024 * 512):
                            if not chunk:
                                continue
                            fp.write(chunk)
                            downloaded += len(chunk)
                            now = time.time()
                            if now - last_edit >= 4.0:
                                last_edit = now
                                await _edit_dl_progress(msg, downloaded, total_size, start_time, engine="HTTPX")

            if os.path.isfile(filepath) and os.path.getsize(filepath) > 0:
                if total_size > 0 and downloaded < total_size:
                    raise RuntimeError(f"Incomplete download ({downloaded}/{total_size} bytes)")
                return filepath
            raise RuntimeError("Downloaded file is empty (0 bytes)")

        except Exception as e:
            last_error = e
            LOGGER.warning(f"HTTPX download attempt {attempt}/{max_retries} failed: {e}")
            if attempt < max_retries:
                await asyncio.sleep(min(8, attempt * 2))

    raise RuntimeError(str(last_error))


async def _curl_fallback_download(url: str, filepath: str, msg) -> str:
    """Resilient curl fallback with retries and auto-resume."""
    os.makedirs(os.path.dirname(filepath) or ".", exist_ok=True)
    start_time = time.time()
    cmd = [
        "curl",
        "-L",
        "--fail",
        "--silent",
        "--show-error",
        "--retry",
        "5",
        "--retry-delay",
        "3",
        "--retry-all-errors",
        "--connect-timeout",
        "30",
        "--max-time",
        "0",
        "-C",
        "-",
        "-A",
        _BROWSER_HEADERS["User-Agent"],
        "-o",
        filepath,
        url,
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    last_edit = 0.0
    while proc.returncode is None:
        await asyncio.sleep(3)
        if time.time() - last_edit >= 4.0 and os.path.isfile(filepath):
            last_edit = time.time()
            await _edit_dl_progress(msg, os.path.getsize(filepath), 0, start_time, engine="CURL")
    _, stderr = await proc.communicate()
    if proc.returncode != 0 or not os.path.isfile(filepath) or os.path.getsize(filepath) == 0:
        err_msg = (stderr.decode("utf-8", errors="replace").strip() if stderr else "") or f"curl exit {proc.returncode}"
        raise RuntimeError(f"Download failed (curl): {err_msg}")
    return filepath


async def handle_url(url: str, filepath: str, msg) -> str:
    """
    Fast direct URL downloader:
      1. Primary engine: aria2c (16 connections/splits, instant allocation, auto-resume)
      2. Fallback #1: async streaming httpx with Range resume
      3. Fallback #2: curl with retries and resume
    """
    os.makedirs(os.path.dirname(filepath) or ".", exist_ok=True)
    errors = []

    if shutil.which("aria2c"):
        try:
            return await _aria2c_download(url, filepath, msg)
        except Exception as e:
            LOGGER.warning(f"aria2c failed ({e}); falling back to httpx...")
            errors.append(f"aria2c: {e}")

    try:
        return await _httpx_download(url, filepath, msg)
    except Exception as e:
        LOGGER.warning(f"httpx failed ({e}); falling back to curl...")
        errors.append(f"httpx: {e}")

    try:
        return await _curl_fallback_download(url, filepath, msg)
    except Exception as e:
        errors.append(f"curl: {e}")
        raise RuntimeError("Download failed: " + " | ".join(errors))


async def handle_encode(filepath, message, msg, audio_map=None, mode="encode", qualities=None, custom_name=None):
    """
    Encode or compress `filepath` for one or multiple target qualities (e.g. ['480', '720']),
    uploading each finished output to the user's destination before cleaning up.
    """
    if not qualities:
        qualities = [None]

    user_id = message.from_user.id
    if await db.get_hardsub(user_id):
        subs = await extract_subs(filepath, msg, user_id)
        if not subs:
            await msg.edit(f"⚠️ {bsc('COULD NOT EXTRACT SUBTITLES FOR HARDSUBBING.')}")
            return None

    total_q = len(qualities)
    uploaded_results = []
    last_link = None
    mode_tag = "COMPRESS" if mode == "compress" else "ENCODE"

    for idx, q in enumerate(qualities, start=1):
        q_label = format_quality_label(q, mode=mode)
        pass_info = f"{idx}/{total_q}" if total_q > 1 else None
        try:
            step_hdr = f"🎬 {BOT_NAME} • {mode_tag} ({idx}/{total_q})" if total_q > 1 else f"🎬 {BOT_NAME} • {mode_tag}"
            await msg.edit(
                f"╭── {bsc(step_hdr)}\n"
                f"│ ▸ {sc('Target')}: <code>{html.escape(q_label)}</code>\n"
                f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
            )
        except Exception:
            pass

        update_task(
            stage="Compressing" if mode == "compress" else "Encoding",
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
        )

        if not new_file:
            if total_q == 1:
                try:
                    await msg.edit(f"❌ {bsc(f'{BOT_NAME} • {mode_tag} FAILED OR CANCELLED.')}")
                except Exception:
                    await message.reply(f"❌ {bsc(f'{BOT_NAME} • {mode_tag} FAILED OR CANCELLED.')}")
                try:
                    if filepath and os.path.isfile(filepath):
                        os.remove(filepath)
                except Exception:
                    pass
                return None
            uploaded_results.append((q_label, None, "Failed/Cancelled"))
            continue

        try:
            await msg.edit(
                f"╭── {bsc(f'📤 {BOT_NAME} • UPLOADING ({idx}/{total_q})')}\n"
                f"│ ▸ {sc('Quality')}: <code>{html.escape(q_label)}</code>\n"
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
            link = await upload_worker(new_file, message, msg)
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

    # Render crisp completion summary
    lines = [f"╭── {bsc(f'✅ {BOT_NAME} • {mode_tag} COMPLETE!')}", "│"]
    for q_label, link, err in uploaded_results:
        if err:
            lines.append(f"│ ❌ <b>{sc(q_label)}</b>: <code>{html.escape(err[:80])}</code>")
        elif link and str(link).startswith("http"):
            lines.append(f"│ ✅ <b>{sc(q_label)}</b>: <a href='{link}'>{sc('Open File')}</a>")
        else:
            lines.append(f"│ ✅ <b>{sc(q_label)}</b>: {sc('Uploaded to destination')}")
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
            path = os.path.join(directory, fname)
            try:
                if os.path.isdir(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
            except OSError:
                pass
