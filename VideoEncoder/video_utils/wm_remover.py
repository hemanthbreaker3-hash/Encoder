import asyncio
import html
import os
import subprocess
import time

from pyrogram.errors import MessageNotModified
from pyrogram.types import InlineKeyboardMarkup, InputMediaPhoto

from .. import BOT_HANDLE, BOT_NAME, LOGGER, download_dir
from ..utils.cmd_parser import parse_wr_spec, resolve_wr_boxes
from ..utils.encoding import get_duration, get_width_height
from ..utils.ui_style import bsc, btn, sc

wr_sessions = {}

_CORNER_LABELS = {
    "tl": "↖️ Top-Left",
    "tc": "⬆️ Top-Center",
    "tr": "↗️ Top-Right",
    "bl": "↙️ Bot-Left",
    "bc": "⬇️ Bot-Center",
    "br": "↘️ Bot-Right",
}

_SIZE_LABELS = {
    "s": "Small (12%)",
    "m": "Medium (18%)",
    "l": "Large (25%)",
}


def _render_preview_frame(filepath: str, boxes: list, width: int, height: int, duration: int) -> str | None:
    """Extract a single JPEG preview frame with bright red drawbox overlays for selected delogo regions."""
    os.makedirs(download_dir, exist_ok=True)
    out_jpg = os.path.join(download_dir, f"wr_prev_{int(time.time() * 1000)}.jpg")
    seek_sec = max(1, min(int(duration * 0.2), max(1, duration - 2))) if duration and duration > 4 else 1

    vf_parts = []
    for (x, y, w, h) in (boxes or []):
        vf_parts.append(f"drawbox=x={x}:y={y}:w={w}:h={h}:color=red@0.85:t=4")
    # Keep preview snappy for Telegram photo upload while preserving aspect ratio
    vf_parts.append("scale='min(1280,iw)':-2")

    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        str(seek_sec),
        "-i",
        filepath,
        "-frames:v",
        "1",
        "-vf",
        ",".join(vf_parts),
        "-q:v",
        "4",
        "-y",
        out_jpg,
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=25)
        if os.path.isfile(out_jpg) and os.path.getsize(out_jpg) > 0:
            return out_jpg
    except Exception as e:
        LOGGER.warning(f"WR preview frame failed: {e}")
    return None


class WatermarkRemoverSelect:
    """
    Interactive Visual Watermark Removal (-wr) Panel:
    - Multi-select corner presets (TL, TC, TR, BL, BC, BR)
    - Box Size toggle (Small 12% / Medium 18% / Large 25%)
    - Custom pixel coordinates (x:y:w:h) via live text reply
    - Live Preview Frame with red drawbox overlay
    - Apply, Skip WR, or Cancel
    """

    def __init__(self, client, message, filepath: str):
        self._client = client
        self._message = message
        self._filepath = filepath
        self._user_id = message.from_user.id if message.from_user else message.chat.id
        self._width, self._height = get_width_height(filepath)
        self._duration = get_duration(filepath)
        self._event = asyncio.Event()
        self._reply = None
        self._is_photo_msg = False
        self._last_preview_path = None
        self.awaiting_custom = False

        # Selected state: default to Top-Right Medium so 1 tap on Apply works immediately
        self._presets: list[str] = ["tr"]
        self._size: str = "m"
        self._custom_boxes: list[str] = []

        self._result = None  # list[str] regions | [] (skip) | -1 (cancel)
        wr_sessions[self._user_id] = self

    def _current_regions(self) -> list[str]:
        regs = [f"{p}:{self._size}" for p in self._presets]
        for cb in self._custom_boxes:
            if cb not in regs:
                regs.append(cb)
        return regs

    def _build_caption(self) -> str:
        regions = self._current_regions()
        boxes = resolve_wr_boxes(regions, self._width, self._height)
        lines = [
            f"╭── {bsc(f'🧽 {BOT_NAME} • WATERMARK REMOVER (-WR)')}",
            f"│ ▸ {sc('Video Resolution')}: <code>{self._width}x{self._height}</code>",
            f"│ ▸ {sc('Box Size')}: <code>{_SIZE_LABELS.get(self._size, 'Medium (18%)')}</code>",
        ]
        if regions:
            lines.append(f"│ ▸ {sc('Selected Regions')} (<code>{len(regions)}</code>):")
            for r, (x, y, w, h) in zip(regions, boxes):
                lines.append(f"│    • <code>{html.escape(r.upper())}</code> → <code>x={x}, y={y}, w={w}, h={h}</code>")
        else:
            lines.append(f"│ ▸ {sc('Selected Regions')}: <i>{sc('None (tap a corner or add custom box)')}</i>")

        if self.awaiting_custom:
            lines.append("│")
            lines.append(
                f"│ 📐 <b>{sc('Send custom box as')} <code>x:y:w:h</code></b> "
                f"({sc('e.g.')} <code>20:15:200:60</code> {sc('or multiple with')} <code>;</code>)"
            )

        lines.append("│")
        lines.append(f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>")
        return "\n".join(lines)

    def _build_markup(self) -> InlineKeyboardMarkup:
        def _cbtn(code: str):
            mark = "✅ " if code in self._presets else ""
            return btn(f"{mark}{_CORNER_LABELS[code]}", callback_data=f"wrsel:tog:{code}")

        rows = [
            [_cbtn("tl"), _cbtn("tc"), _cbtn("tr")],
            [_cbtn("bl"), _cbtn("bc"), _cbtn("br")],
            [
                btn(f"{'● ' if self._size == 's' else ''}🔹 Small", callback_data="wrsel:sz:s"),
                btn(f"{'● ' if self._size == 'm' else ''}🔸 Medium", callback_data="wrsel:sz:m"),
                btn(f"{'● ' if self._size == 'l' else ''}🔶 Large", callback_data="wrsel:sz:l"),
            ],
            [
                btn("📐 Custom x:y:w:h", callback_data="wrsel:custom"),
                btn("👁 Preview Box", callback_data="wrsel:preview"),
            ],
            [
                btn("♻️ Clear", callback_data="wrsel:clear"),
                btn("⏭ Skip WR", callback_data="wrsel:skip"),
                btn("🛑 Cancel", callback_data="wrsel:cancel"),
            ],
            [
                btn("✅ Apply & Process", callback_data="wrsel:done"),
            ],
        ]
        return InlineKeyboardMarkup(rows)

    def _cleanup_preview(self):
        if self._last_preview_path and os.path.isfile(self._last_preview_path):
            try:
                os.remove(self._last_preview_path)
            except OSError:
                pass
        self._last_preview_path = None

    async def _update_panel(self, refresh_photo: bool = False):
        caption = self._build_caption()
        markup = self._build_markup()
        if not self._reply:
            return
        try:
            if self._is_photo_msg and refresh_photo:
                boxes = resolve_wr_boxes(self._current_regions(), self._width, self._height)
                new_jpg = await asyncio.to_thread(
                    _render_preview_frame, self._filepath, boxes, self._width, self._height, self._duration
                )
                if new_jpg:
                    self._cleanup_preview()
                    self._last_preview_path = new_jpg
                    await self._reply.edit_media(
                        InputMediaPhoto(media=new_jpg, caption=caption),
                        reply_markup=markup,
                    )
                    return
            if self._is_photo_msg:
                await self._reply.edit_caption(caption=caption, reply_markup=markup)
            else:
                await self._reply.edit_text(text=caption, reply_markup=markup)
        except MessageNotModified:
            pass
        except Exception as e:
            LOGGER.debug(f"WR panel update skipped: {e}")

    async def get_regions(self):
        boxes = resolve_wr_boxes(self._current_regions(), self._width, self._height)
        prev_jpg = await asyncio.to_thread(
            _render_preview_frame, self._filepath, boxes, self._width, self._height, self._duration
        )
        caption = self._build_caption()
        markup = self._build_markup()

        if prev_jpg and os.path.isfile(prev_jpg):
            self._last_preview_path = prev_jpg
            try:
                self._reply = await self._message.reply_photo(
                    photo=prev_jpg,
                    caption=caption,
                    reply_markup=markup,
                    quote=True,
                )
                self._is_photo_msg = True
            except Exception as e:
                LOGGER.warning(f"WR preview photo send failed, falling back to text panel: {e}")
                self._reply = await self._message.reply_text(text=caption, reply_markup=markup, quote=True)
                self._is_photo_msg = False
        else:
            self._reply = await self._message.reply_text(text=caption, reply_markup=markup, quote=True)
            self._is_photo_msg = False

        try:
            await asyncio.wait_for(self._event.wait(), timeout=180)
        except asyncio.TimeoutError:
            self._result = self._current_regions()
            try:
                await self._message.reply_text(f"⏱ {bsc('WR SELECTOR TIMED OUT — APPLYING SELECTED REGIONS.')}")
            except Exception:
                pass
        finally:
            wr_sessions.pop(self._user_id, None)
            self._cleanup_preview()
            if self._reply:
                try:
                    await self._reply.delete()
                except Exception:
                    pass
        return self._result

    async def handle_callback(self, cb):
        if cb.from_user and cb.from_user.id != self._user_id:
            await cb.answer("This panel belongs to another user.", show_alert=True)
            return

        parts = (cb.data or "").split(":")
        action = parts[1] if len(parts) > 1 else ""
        arg = parts[2] if len(parts) > 2 else ""

        if action == "tog" and arg in _CORNER_LABELS:
            self.awaiting_custom = False
            if arg in self._presets:
                self._presets.remove(arg)
            else:
                self._presets.append(arg)
            await cb.answer(f"Toggled {_CORNER_LABELS[arg]}")
            await self._update_panel(refresh_photo=False)
            return

        if action == "sz" and arg in _SIZE_LABELS:
            self.awaiting_custom = False
            self._size = arg
            await cb.answer(f"Box size: {_SIZE_LABELS[arg]}")
            await self._update_panel(refresh_photo=False)
            return

        if action == "custom":
            self.awaiting_custom = True
            await cb.answer("Send x:y:w:h in chat (e.g. 20:15:200:60)", show_alert=False)
            await self._update_panel(refresh_photo=False)
            return

        if action == "preview":
            self.awaiting_custom = False
            await cb.answer("Rendering preview with red delogo box...", show_alert=False)
            await self._update_panel(refresh_photo=True)
            return

        if action == "clear":
            self.awaiting_custom = False
            self._presets.clear()
            self._custom_boxes.clear()
            await cb.answer("Cleared all regions.")
            await self._update_panel(refresh_photo=False)
            return

        if action == "skip":
            self._result = []
            await cb.answer("Skipping watermark removal.")
            self._event.set()
            return

        if action == "cancel":
            self._result = -1
            await cb.answer("Task cancelled.")
            self._event.set()
            return

        if action == "done":
            regs = self._current_regions()
            if not regs:
                await cb.answer("Select at least 1 corner or custom box (or tap Skip WR).", show_alert=True)
                return
            self._result = regs
            await cb.answer(f"Applying {len(regs)} delogo region(s)!")
            self._event.set()
            return

    async def handle_custom_message(self, message):
        raw = (message.text or "").strip()
        if not raw or raw.startswith("/"):
            return
        parsed = parse_wr_spec(raw)
        if not parsed:
            try:
                await message.reply_text(
                    f"⚠️ {bsc('INVALID COORDINATES!')}\n"
                    f"{sc('Use')} <code>x:y:w:h</code> ({sc('e.g.')} <code>20:15:200:60</code>) "
                    f"{sc('or presets like')} <code>tr,bl</code>."
                )
            except Exception:
                pass
            return
        self.awaiting_custom = False
        for item in parsed:
            if item not in self._custom_boxes:
                self._custom_boxes.append(item)
        try:
            await message.delete()
        except Exception:
            pass
        await self._update_panel(refresh_photo=True)
