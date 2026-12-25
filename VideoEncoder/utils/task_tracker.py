import html
import math
import time
from typing import Any, Dict, Optional

from pyrogram.types import InlineKeyboardMarkup

from .. import BOT_HANDLE, BOT_NAME
from .ui_style import bsc, btn, sc

_ACTIVE_TASK: Optional[Dict[str, Any]] = None


def _fmt_time(seconds: float) -> str:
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


def make_progress_bar(percent: float, length: int = 12) -> str:
    pct = max(0.0, min(100.0, float(percent or 0.0)))
    filled = max(0, min(length, math.floor(pct / (100.0 / length))))
    return "█" * filled + "░" * (length - filled)


def progress_buttons() -> InlineKeyboardMarkup:
    """Standard progress bar buttons: Cancel (red) + Stats (blue) on row 1, Refresh (green) below on row 2."""
    return InlineKeyboardMarkup(
        [
            [
                btn("🛑 Cancel", callback_data="cancel", style="danger"),
                btn("📊 Stats", callback_data="stats", style="primary"),
            ],
            [
                btn("🔄 Refresh", callback_data="progress_refresh", style="success"),
            ],
        ]
    )


def start_task(
    user_id: int,
    chat_id: int,
    filename: str = "Processing...",
    stage: str = "Initializing",
    mode: str = "encode",
    quality: str = "Source",
    pass_info: Optional[str] = None,
) -> None:
    global _ACTIVE_TASK
    now = time.time()
    _ACTIVE_TASK = {
        "user_id": int(user_id) if user_id is not None else 0,
        "chat_id": int(chat_id) if chat_id is not None else 0,
        "filename": filename or "Processing...",
        "stage": stage,
        "mode": mode,
        "quality": quality,
        "pass_info": pass_info,
        "percent": 0.0,
        "speed": "—",
        "processed": "—",
        "total": "—",
        "out_size": "",
        "conns": "",
        "engine": "",
        "elapsed": "0s",
        "eta": "Calculating...",
        "started_at": now,
        "stage_started_at": now,
        "updated_at": now,
    }


def update_task(**kwargs: Any) -> None:
    global _ACTIVE_TASK
    if _ACTIVE_TASK is None:
        return
    new_stage = kwargs.get("stage")
    if new_stage and new_stage != _ACTIVE_TASK.get("stage"):
        _ACTIVE_TASK["stage_started_at"] = time.time()
        _ACTIVE_TASK["out_size"] = ""
        _ACTIVE_TASK["conns"] = ""
        _ACTIVE_TASK["engine"] = ""
    for k, v in kwargs.items():
        if v is not None:
            _ACTIVE_TASK[k] = v
    _ACTIVE_TASK["updated_at"] = time.time()


def get_active_task() -> Optional[Dict[str, Any]]:
    if _ACTIVE_TASK is None:
        return None
    return dict(_ACTIVE_TASK)


def clear_task() -> None:
    global _ACTIVE_TASK
    _ACTIVE_TASK = None


def render_live_progress_card(task: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Render the unified boxed progress bar card for Encode, Compress, ARIA2C, Download, or Upload."""
    t = task if task is not None else get_active_task()
    if not t:
        return None

    stage = str(t.get("stage") or "Processing")
    stage_low = stage.lower()
    pass_info = f" ({t['pass_info']})" if t.get("pass_info") else ""

    if "compress" in stage_low:
        icon = "🗜"
        header = f"{BOT_NAME} • COMPRESSING{pass_info}"
    elif "encod" in stage_low:
        icon = "🎬"
        header = f"{BOT_NAME} • ENCODING{pass_info}"
    elif "aria2" in stage_low:
        icon = "⚡"
        header = f"{BOT_NAME} • ARIA2C DOWNLOAD"
    elif "upload" in stage_low:
        icon = "📤"
        header = f"{BOT_NAME} • UPLOADING{pass_info}"
    elif "download" in stage_low:
        icon = "📥"
        header = f"{BOT_NAME} • DOWNLOADING"
    else:
        icon = "⚙️"
        header = f"{BOT_NAME} • {stage.upper()}{pass_info}"

    pct = float(t.get("percent") or 0.0)
    bar = make_progress_bar(pct, length=12)
    fname = html.escape(str(t.get("filename") or "Media Task")[:52])
    speed = html.escape(str(t.get("speed") or "—"))
    processed = html.escape(str(t.get("processed") or "—"))
    total = html.escape(str(t.get("total") or "—"))
    eta = html.escape(str(t.get("eta") or "Calculating..."))
    elapsed = html.escape(
        str(t.get("elapsed") or _fmt_time(time.time() - float(t.get("stage_started_at") or time.time())))
    )
    quality = html.escape(str(t.get("quality") or ""))
    out_size = html.escape(str(t.get("out_size") or ""))
    conns = html.escape(str(t.get("conns") or ""))
    engine = html.escape(str(t.get("engine") or ""))

    lines = [
        f"╭── {bsc(f'{icon} {header}')}",
        f"│ ▸ {sc('File')}: <code>{fname}</code>",
    ]

    if "encod" in stage_low or "compress" in stage_low:
        lines.append(
            f"│ ▸ {sc('Target')}: <code>{quality or 'Source'}</code>  •  {sc('Speed')}: <code>{speed}</code>"
        )
        lines.append("│")
        lines.append(f"│ ▓ [{bar}] <code>{pct:.1f}%</code>")
        lines.append(f"│ ▸ {sc('Progress')}: <code>{processed}</code> / <code>{total}</code>")
        if out_size:
            lines.append(f"│ ▸ {sc('Output')}: <code>{out_size}</code>  •  {sc('ETA')}: <code>{eta}</code>")
        else:
            lines.append(f"│ ▸ {sc('ETA')}: <code>{eta}</code>")
        lines.append(f"│ ▸ {sc('Elapsed')}: <code>{elapsed}</code>")
    elif "aria2" in stage_low:
        eng_lbl = engine or "ARIA2C 16x"
        conn_part = f"  •  {sc('Conns')}: <code>{conns}</code>" if conns else ""
        lines.append(f"│ ▸ {sc('Engine')}: <code>{eng_lbl}</code>{conn_part}")
        lines.append("│")
        lines.append(f"│ ▓ [{bar}] <code>{pct:.1f}%</code>")
        lines.append(f"│ ▸ {sc('Progress')}: <code>{processed}</code> / <code>{total}</code>")
        lines.append(f"│ ▸ {sc('Speed')}: <code>{speed}</code>  •  {sc('ETA')}: <code>{eta}</code>")
        lines.append(f"│ ▸ {sc('Elapsed')}: <code>{elapsed}</code>")
    else:
        lines.append("│")
        lines.append(f"│ ▓ [{bar}] <code>{pct:.1f}%</code>")
        lines.append(f"│ ▸ {sc('Progress')}: <code>{processed}</code> / <code>{total}</code>")
        lines.append(f"│ ▸ {sc('Speed')}: <code>{speed}</code>  •  {sc('ETA')}: <code>{eta}</code>")
        lines.append(f"│ ▸ {sc('Elapsed')}: <code>{elapsed}</code>")

    lines.append(f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>")
    return "\n".join(lines)
