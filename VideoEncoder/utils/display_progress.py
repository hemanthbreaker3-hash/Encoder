import math
import time

from .task_tracker import progress_buttons, render_live_progress_card, update_task

_last_update_times = {}


async def progress_for_pyrogram(current, total, ud_type, message, start):
    now = time.time()
    diff = now - start
    msg_key = (message.chat.id, message.id)
    last_t = _last_update_times.get(msg_key, 0.0)

    percentage = (current * 100 / total) if total > 0 else 0.0
    speed = (current / diff) if diff > 0 else 0.0
    time_to_completion = round((total - current) / speed) if speed > 0 else 0
    eta_str = TimeFormatter(seconds=time_to_completion) if time_to_completion > 0 else "0s"
    elapsed_str = TimeFormatter(diff)
    stage = "Uploading" if "upload" in (ud_type or "").lower() else "Downloading"

    # Always keep live telemetry fresh for /mytask and Refresh button
    update_task(
        stage=stage,
        percent=percentage,
        speed=humanbytes(speed) + "/s",
        processed=humanbytes(current),
        total=humanbytes(total),
        elapsed=elapsed_str,
        eta=eta_str,
    )

    if current == total or (now - last_t) >= 5.0:
        _last_update_times[msg_key] = now
        if current == total:
            _last_update_times.pop(msg_key, None)
        try:
            text = render_live_progress_card()
            if text:
                await message.edit(text=text, reply_markup=progress_buttons())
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
