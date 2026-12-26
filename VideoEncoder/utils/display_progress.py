import asyncio
import math
import time

from .. import BOT_HANDLE, BOT_NAME
from .task_tracker import progress_buttons, render_live_progress_card, update_task
from .ui_style import bsc, sc

_last_update_times = {}
_edit_inflight = set()


def _render_standalone_bar(ud_type: str, pct: float, processed: str, total: str, speed: str, elapsed: str, eta: str) -> str:
    blocks = 12
    filled = max(0, min(blocks, int(round((pct / 100.0) * blocks))))
    bar = "■" * filled + "□" * (blocks - filled)
    return (
        f"╭── {bsc(f'✦ {BOT_NAME} • {ud_type} ✦')}\n"
        f"│ <code>[{bar}] {pct:.1f}%</code>\n"
        f"│ ▸ {sc('Processed')}: <code>{processed}</code> / <code>{total}</code>\n"
        f"│ ▸ {sc('Speed')}: <code>{speed}</code>  •  {sc('ETA')}: <code>{eta}</code>\n"
        f"│ ▸ {sc('Elapsed')}: <code>{elapsed}</code>\n"
        f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
    )


async def _bg_edit_progress(msg_key, message, ud_type, stage, percentage, proc_str, tot_str, spd_str, elapsed_str, eta_str):
    try:
        text = render_live_progress_card()
        if text:
            await message.edit(text=text, reply_markup=progress_buttons())
        else:
            standalone = _render_standalone_bar(
                ud_type or stage, percentage, proc_str, tot_str, spd_str, elapsed_str, eta_str
            )
            await message.edit(text=standalone)
    except Exception:
        pass
    finally:
        _edit_inflight.discard(msg_key)


async def progress_for_pyrogram(current, total, ud_type, message, start):
    """Non-blocking progress reporter: never stalls MTProto upload/download chunk loops."""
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
    proc_str = humanbytes(current)
    tot_str = humanbytes(total)
    spd_str = humanbytes(speed) + "/s"

    # Keep live telemetry fresh in memory (zero network I/O)
    update_task(
        stage=stage,
        percent=percentage,
        speed=spd_str,
        processed=proc_str,
        total=tot_str,
        elapsed=elapsed_str,
        eta=eta_str,
    )

    if current == total or ((now - last_t) >= 3.5 and msg_key not in _edit_inflight):
        _last_update_times[msg_key] = now
        if current == total:
            _last_update_times.pop(msg_key, None)
        if msg_key not in _edit_inflight:
            _edit_inflight.add(msg_key)
            asyncio.create_task(
                _bg_edit_progress(
                    msg_key, message, ud_type, stage, percentage, proc_str, tot_str, spd_str, elapsed_str, eta_str
                )
            )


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
