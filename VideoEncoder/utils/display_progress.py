import math
import time

from .. import BOT_HANDLE, BOT_NAME, PROGRESS
from .task_tracker import update_task

_last_update_times = {}


async def progress_for_pyrogram(current, total, ud_type, message, start):
    now = time.time()
    diff = now - start
    msg_key = (message.chat.id, message.id)
    last_t = _last_update_times.get(msg_key, 0.0)

    if current == total or (now - last_t) >= 5.0:
        _last_update_times[msg_key] = now
        if current == total:
            _last_update_times.pop(msg_key, None)
        try:
            percentage = (current * 100 / total) if total > 0 else 0.0
            speed = (current / diff) if diff > 0 else 0.0
            time_to_completion = round((total - current) / speed) if speed > 0 else 0
            eta_str = TimeFormatter(seconds=time_to_completion) if time_to_completion > 0 else "0s"
            filled = max(0, min(10, math.floor(percentage / 10)))
            progress_bar = "█" * filled + "░" * (10 - filled)

            stage = "Uploading" if "upload" in (ud_type or "").lower() else "Downloading"
            update_task(
                stage=stage,
                percent=percentage,
                speed=humanbytes(speed) + "/s",
                processed=humanbytes(current),
                total=humanbytes(total),
                elapsed=TimeFormatter(diff),
                eta=eta_str,
            )

            tmp = (
                f"[{progress_bar}] <code>{percentage:.1f}%</code>"
                + PROGRESS.format(
                    humanbytes(current),
                    humanbytes(total),
                    humanbytes(speed) + "/s",
                    eta_str,
                )
            )
            await message.edit(
                text=f"<b>{ud_type}</b>\n{tmp}\n<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
            )
        except Exception:
            pass


async def progress_for_url(downloader, msg):
    total_length = downloader.filesize if downloader.filesize else 0
    downloaded = downloader.get_dl_size() or 0
    speed = downloader.get_speed(human=True) or "0 B/s"
    estimated_total_time = downloader.get_eta(human=True) or "Calculating..."
    percentage = (downloader.get_progress() or 0) * 100
    filled = max(0, min(10, math.floor(percentage / 10)))
    progress_bar = "█" * filled + "░" * (10 - filled)
    progress_str = (
        f"<b>📥 Downloading from URL...</b>\n"
        f"[{progress_bar}] <code>{percentage:.1f}%</code>"
        + PROGRESS.format(
            humanbytes(downloaded),
            humanbytes(total_length),
            speed,
            estimated_total_time,
        )
        + f"\n<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
    )
    try:
        await msg.edit_text(progress_str)
    except Exception:
        pass


def humanbytes(size):
    """Humanize byte size."""
    if not size or size <= 0:
        return "0 B"
    power = 1024
    t_n = 0
    power_dict = {0: "", 1: "K", 2: "M", 3: "G", 4: "T", 5: "P"}
    while size >= power and t_n < 5:
        size /= power
        t_n += 1
    return f"{size:.2f} {power_dict[t_n]}B"


def TimeFormatter(seconds: float) -> str:
    """Humanize duration in seconds."""
    if seconds is None or seconds <= 0:
        return "0s"
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if secs or not parts:
        parts.append(f"{secs}s")
    return ", ".join(parts)
