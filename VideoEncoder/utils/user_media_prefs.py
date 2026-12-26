import asyncio
import hashlib
import os
import subprocess
import urllib.request
import json
from typing import List, Optional, Tuple

from .. import BOT_HANDLE, BOT_NAME, LOGGER, app, bot_token, download_dir
from .database.access_db import db

_thumb_dl_locks: dict[str, asyncio.Lock] = {}

TELEGRAM_THUMB_MAX_DIM = 320
TELEGRAM_THUMB_MAX_BYTES = 195 * 1024  # Strictly under Telegram's 200 KB hard limit


async def resolve_user_metadata(user_id: Optional[int], no_meta: bool = False) -> Optional[str]:
    """
    Resolve the active FFmpeg metadata tag for a user.
    Applies whenever metadata is enabled (default True) and not suppressed by -nometa.
    Priority: User custom metadata (/settings) -> Global panel metadata (/panel) -> Default brand tag.
    """
    if no_meta or not user_id:
        return None
    try:
        meta_on = await db.get_metadata_w(int(user_id))
    except Exception:
        meta_on = True
    if meta_on is False:
        return None
    user_meta = None
    global_meta = None
    try:
        user_meta = await db.get_user_metadata(int(user_id))
    except Exception:
        pass
    if not user_meta:
        try:
            global_meta = await db.get_custom_metadata()
        except Exception:
            pass
    tag = (user_meta or global_meta or f"{BOT_NAME} ({BOT_HANDLE})").strip()
    return tag or None


def build_ffmpeg_metadata_args(
    meta_tag: Optional[str],
    *,
    include_video: bool = True,
    include_audio: bool = True,
    include_subs: bool = True,
    is_mp4: bool = False,
) -> List[str]:
    """
    Build comprehensive FFmpeg container + stream metadata flags so players
    (VLC, MX Player, MPV, Telegram, MediaInfo) consistently show the configured metadata.
    """
    if not meta_tag:
        return []
    tag = str(meta_tag).strip()
    if not tag:
        return []

    args: List[str] = [
        "-metadata", f"title={tag}",
        "-metadata", f"comment={tag}",
        "-metadata", f"artist={tag}",
        "-metadata", f"encoded_by={tag}",
    ]
    if include_video:
        args.extend(["-metadata:s:v", f"title={tag}"])
        if is_mp4:
            args.extend(["-metadata:s:v", f"handler_name={tag}"])
    if include_audio:
        args.extend(["-metadata:s:a", f"title={tag}"])
        if is_mp4:
            args.extend(["-metadata:s:a", f"handler_name={tag}"])
    if include_subs:
        args.extend(["-metadata:s:s", f"title={tag}"])
        if is_mp4:
            args.extend(["-metadata:s:s", f"handler_name={tag}"])
    return args


def normalize_telegram_thumb_sync(src_path: str, dst_path: str) -> Optional[str]:
    """
    Convert any source image into a Telegram-compliant thumbnail:
    - RGB JPEG (never PNG/WebP/RGBA/CMYK)
    - Max 320x320 preserving aspect ratio
    - Strictly <= 195 KB (Telegram silently ignores thumbs > 200 KB or > 320px)
    """
    if not src_path or not os.path.isfile(src_path) or os.path.getsize(src_path) == 0:
        return None
    os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)
    tmp_out = f"{dst_path}.tmp.jpg"

    # 1. Primary path: Pillow
    try:
        from PIL import Image

        with Image.open(src_path) as im:
            im = im.convert("RGB")
            im.thumbnail((TELEGRAM_THUMB_MAX_DIM, TELEGRAM_THUMB_MAX_DIM), Image.Resampling.LANCZOS)
            for q in (88, 78, 68, 56, 45, 35):
                im.save(tmp_out, format="JPEG", quality=q, optimize=True)
                if os.path.isfile(tmp_out) and os.path.getsize(tmp_out) <= TELEGRAM_THUMB_MAX_BYTES:
                    os.replace(tmp_out, dst_path)
                    return dst_path
            if os.path.isfile(tmp_out) and os.path.getsize(tmp_out) > 0:
                os.replace(tmp_out, dst_path)
                return dst_path
    except Exception as pil_err:
        LOGGER.debug(f"Pillow thumb normalize fallback to ffmpeg: {pil_err}")

    # 2. Fallback path: FFmpeg
    try:
        for qv in ("4", "8", "14"):
            cmd = [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-i", src_path,
                "-vf", f"scale='min({TELEGRAM_THUMB_MAX_DIM},iw)':'min({TELEGRAM_THUMB_MAX_DIM},ih)':force_original_aspect_ratio=decrease",
                "-frames:v", "1",
                "-q:v", qv,
                tmp_out,
            ]
            subprocess.run(cmd, check=True, capture_output=True, timeout=30)
            if os.path.isfile(tmp_out) and os.path.getsize(tmp_out) <= TELEGRAM_THUMB_MAX_BYTES:
                os.replace(tmp_out, dst_path)
                return dst_path
        if os.path.isfile(tmp_out) and os.path.getsize(tmp_out) > 0:
            os.replace(tmp_out, dst_path)
            return dst_path
    except Exception as ff_err:
        LOGGER.warning(f"FFmpeg thumb normalize failed: {ff_err}")
    finally:
        if os.path.isfile(tmp_out):
            try:
                os.remove(tmp_out)
            except OSError:
                pass

    return src_path if os.path.isfile(src_path) and os.path.getsize(src_path) > 0 else None


def _download_bot_api_file_sync(token: str, file_id: str, dst_path: str) -> Optional[str]:
    if not token or not file_id:
        return None
    try:
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/getFile",
            data=json.dumps({"file_id": file_id}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        if not data.get("ok"):
            return None
        file_path = (data.get("result") or {}).get("file_path")
        if not file_path:
            return None
        file_url = f"https://api.telegram.org/file/bot{token}/{file_path}"
        with urllib.request.urlopen(file_url, timeout=30) as fresp:
            raw = fresp.read()
        if not raw:
            return None
        os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)
        with open(dst_path, "wb") as fp:
            fp.write(raw)
        return dst_path
    except Exception as e:
        LOGGER.debug(f"Bot API getFile thumb fallback failed: {e}")
        return None


def clear_user_thumb_cache(user_id: Optional[int]) -> None:
    """Remove cached normalized thumbnails for a user when they replace or delete their thumbnail."""
    if not user_id:
        return
    cache_dir = os.path.join(download_dir, "thumb_cache")
    if not os.path.isdir(cache_dir):
        return
    prefix = f"u{int(user_id)}_"
    for fn in os.listdir(cache_dir):
        if fn.startswith(prefix):
            try:
                os.remove(os.path.join(cache_dir, fn))
            except OSError:
                pass


async def get_user_thumb_path(
    user_id: Optional[int],
    custom_thumb: Optional[str] = None,
) -> Tuple[Optional[str], bool]:
    """
    Resolve and cache the user's configured custom thumbnail as a Telegram-compliant
    320x320 RGB JPEG (<= 195 KB). Falls back from cbgram download_media to Official
    Telegram Bot API getFile if needed.
    Returns (local_jpg_path, is_cached_bool).
    """
    if not user_id:
        return None, False
    uid = int(user_id)
    if custom_thumb is None:
        try:
            custom_thumb = await db.get_thumbnail(uid)
        except Exception:
            custom_thumb = None
    if not custom_thumb:
        return None, False

    cache_dir = os.path.join(download_dir, "thumb_cache")
    os.makedirs(cache_dir, exist_ok=True)
    key_hash = hashlib.md5(f"{uid}:{custom_thumb}".encode("utf-8", errors="ignore")).hexdigest()[:16]
    cached_path = os.path.join(cache_dir, f"u{uid}_{key_hash}_tg320.jpg")
    if os.path.isfile(cached_path) and 0 < os.path.getsize(cached_path) <= TELEGRAM_THUMB_MAX_BYTES:
        return cached_path, True

    lock = _thumb_dl_locks.setdefault(cached_path, asyncio.Lock())
    async with lock:
        if os.path.isfile(cached_path) and 0 < os.path.getsize(cached_path) <= TELEGRAM_THUMB_MAX_BYTES:
            return cached_path, True
        raw_path = os.path.join(cache_dir, f"u{uid}_{key_hash}_raw")
        downloaded = None
        # If custom_thumb is already a valid local file path, use it directly
        if isinstance(custom_thumb, str) and os.path.isfile(custom_thumb):
            downloaded = custom_thumb
        else:
            try:
                dl = await app.download_media(custom_thumb, file_name=raw_path)
                if dl and os.path.isfile(dl) and os.path.getsize(dl) > 0:
                    downloaded = dl
            except Exception as e:
                LOGGER.warning(f"cbgram custom thumbnail download failed (trying Bot API): {e}")

            if not downloaded:
                downloaded = await asyncio.to_thread(
                    _download_bot_api_file_sync, bot_token, str(custom_thumb), raw_path
                )

        if downloaded:
            norm = await asyncio.to_thread(normalize_telegram_thumb_sync, downloaded, cached_path)
            if downloaded != cached_path and downloaded == raw_path and os.path.isfile(raw_path):
                try:
                    os.remove(raw_path)
                except OSError:
                    pass
            if norm and os.path.isfile(norm) and os.path.getsize(norm) > 0:
                return norm, True

    return None, False
