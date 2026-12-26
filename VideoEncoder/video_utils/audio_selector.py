import asyncio
from asyncio import Event, wait_for
import copy
import html
from time import time

from pyrogram.errors import MessageNotModified
from pyrogram.types import CallbackQuery, InlineKeyboardMarkup

from .. import BOT_HANDLE, BOT_NAME, LOGGER
from ..utils.display_progress import TimeFormatter
from ..utils.ui_style import bsc, btn, sc

# Global registry for active /af sessions keyed by user_id
sessions = {}

_PAGE_SIZE = 5
_LANG_PRESETS = [
    ("Telugu", "tel"),
    ("Hindi", "hin"),
    ("English", "eng"),
    ("Tamil", "tam"),
    ("Japanese", "jpn"),
    ("Malayalam", "mal"),
    ("Kannada", "kan"),
    ("Korean", "kor"),
    ("Undetermined", "und"),
]


class AudioSelect:
    """
    Full interactive /af Audio Track Manager:
    - Keep / Remove (Delete) individual audio tracks
    - Remove All Audio (Mute output)
    - Keep Only 1 Track (1-tap isolation)
    - Reorder tracks (Up / Down / Jump to Default #1)
    - Edit track Language tag (quick presets) & Custom Title (live text reply)
    - Reset All to original tracks
    - Clean pagination for multi-audio files
    """

    def __init__(self, client, message):
        self._is_cancelled = False
        self._reply = None
        self._time = time()
        self.client = client
        self.message = message
        self.aud_streams = {}
        self._orig_streams = {}
        self.event = Event()
        self.streams = -1
        self.page = 0
        self.editing_idx = None
        self.awaiting_title_idx = None

    async def get_buttons(self, streams):
        self.streams = streams
        for stream in self.streams:
            if stream.get("codec_type") == "audio":
                index = stream.get("index")
                tags = stream.get("tags") or {}
                codec = (stream.get("codec_name") or "audio").upper()
                ch = stream.get("channel_layout") or f"{stream.get('channels', '?')}ch"
                self.aud_streams[index] = {
                    "map": index,
                    "title": tags.get("title") or "",
                    "lang": (tags.get("language") or tags.get("LANGUAGE") or "und").lower(),
                    "codec": codec,
                    "ch": ch,
                    "kept": True,
                }

        if not self.aud_streams:
            LOGGER.info("AudioSelect: No audio streams found")
            return -1, -1

        self._orig_streams = copy.deepcopy(self.aud_streams)
        user_id = self.message.from_user.id if self.message.from_user else self.message.chat.id
        sessions[user_id] = self
        LOGGER.info(f"AudioSelect: Registered session for user {user_id} ({len(self.aud_streams)} tracks)")

        try:
            await self._render()
            await wait_for(self.event.wait(), timeout=300)
        except asyncio.TimeoutError:
            LOGGER.warning("AudioSelect: Timeout")
            self._is_cancelled = True
        finally:
            sessions.pop(user_id, None)

        if self._is_cancelled:
            if self._reply:
                try:
                    await self._reply.edit(f"🛑 {bsc(f'{BOT_NAME} • AUDIO MANAGER CANCELLED!')}")
                except Exception:
                    pass
            return -1, -1

        if self._reply:
            try:
                await self._reply.delete()
            except Exception:
                pass

        kept_tracks = [
            {
                "map": info["map"],
                "title": info["title"],
                "lang": info["lang"],
            }
            for info in self.aud_streams.values()
            if info.get("kept", True)
        ]

        if not kept_tracks:
            plan = {"mute": True, "tracks": []}
        else:
            plan = {"mute": False, "tracks": kept_tracks}

        LOGGER.info(f"AudioSelect: Returning plan mute={plan['mute']} tracks={len(kept_tracks)}")
        return plan, self.aud_streams

    def _build_main_view(self):
        all_keys = list(self.aud_streams.keys())
        total = len(all_keys)
        kept_list = [k for k in all_keys if self.aud_streams[k].get("kept", True)]
        total_pages = max(1, (total + _PAGE_SIZE - 1) // _PAGE_SIZE)
        self.page = max(0, min(self.page, total_pages - 1))
        start = self.page * _PAGE_SIZE
        page_keys = all_keys[start : start + _PAGE_SIZE]

        remaining = max(0, 300 - (time() - self._time))
        lines = [
            f"╭── {bsc(f'🎛 {BOT_NAME} • AUDIO TRACK MANAGER')}",
            f"│ ▸ {sc('Tracks')}: <code>{len(kept_list)}/{total} {sc('Kept')}</code>  •  {sc('Page')} <code>{self.page + 1}/{total_pages}</code>  •  ⏱ <code>{TimeFormatter(remaining)}</code>",
            "│",
        ]

        kept_order_pos = {k: i for i, k in enumerate(kept_list, start=1)}
        for k in page_keys:
            st = self.aud_streams[k]
            is_kept = st.get("kept", True)
            if is_kept:
                pos = kept_order_pos[k]
                badge = "⭐ DEF" if pos == 1 else f"#{pos}"
                status_ico = "✅"
            else:
                badge = "DEL"
                status_ico = "🗑"
            lang = html.escape((st.get("lang") or "und").upper())
            title = html.escape((st.get("title") or f"Track {k}")[:28])
            meta = f"{st.get('codec', '')} {st.get('ch', '')}".strip()
            lines.append(f"│ {status_ico} <b>[{badge}]</b> <code>{lang}</code> • {title} (<code>{html.escape(meta)}</code>)")

        if not kept_list:
            lines.append(f"│\n│ 🔇 <i>{sc('All audio tracks removed — output will have NO audio!')}</i>")

        lines.append("│")
        lines.append(f"│ <i>{sc('Tap track to Keep/Delete • ▲/▼ Reorder • ⭐ Default • ✏️ Edit')}</i>")
        lines.append(f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>")
        text = "\n".join(lines)

        rows = []
        for k in page_keys:
            st = self.aud_streams[k]
            is_kept = st.get("kept", True)
            ico = "✅" if is_kept else "🗑"
            lbl = f"{ico} {(st.get('lang') or 'und').upper()} | {(st.get('title') or f'#{k}')[:12]}"
            rows.append([
                btn(lbl, callback_data=f"audiosel toggle {k}", style="success" if is_kept else "danger"),
                btn("▲", callback_data=f"audiosel up {k}"),
                btn("▼", callback_data=f"audiosel down {k}"),
                btn("⭐", callback_data=f"audiosel def {k}"),
                btn("✏️", callback_data=f"audiosel edit {k}", style="primary"),
            ])

        if total_pages > 1:
            nav = []
            if self.page > 0:
                nav.append(btn("⬅️ Prev", callback_data=f"audiosel page {self.page - 1}", style="primary"))
            if self.page < total_pages - 1:
                nav.append(btn("Next ➡️", callback_data=f"audiosel page {self.page + 1}", style="primary"))
            if nav:
                rows.append(nav)

        rows.append([
            btn("🔇 Remove All", callback_data="audiosel muteall", style="danger"),
            btn("♻️ Reset All", callback_data="audiosel reset"),
        ])
        rows.append([
            btn("✅ Done & Process", callback_data="audiosel done", style="success"),
            btn("🛑 Cancel", callback_data="audiosel cancel", style="danger"),
        ])
        return text, InlineKeyboardMarkup(rows)

    def _build_edit_view(self, idx: int):
        st = self.aud_streams.get(idx)
        if not st:
            self.editing_idx = None
            return self._build_main_view()

        is_kept = st.get("kept", True)
        lang = html.escape((st.get("lang") or "und").upper())
        title = html.escape(st.get("title") or "(None)")
        meta = f"{st.get('codec', '')} {st.get('ch', '')}".strip()

        await_note = (
            f"\n│\n│ 📝 <b>{sc('Send the new track title as a text message now!')}</b>"
            if self.awaiting_title_idx == idx
            else ""
        )
        text = (
            f"╭── {bsc(f'✏️ EDIT AUDIO TRACK #{idx}')}\n"
            f"│ ▸ {sc('Status')}: <code>{'Kept ✅' if is_kept else 'Deleted 🗑'}</code>\n"
            f"│ ▸ {sc('Stream')}: <code>{html.escape(meta)}</code>\n"
            f"│ ▸ {sc('Language')}: <code>{lang}</code>\n"
            f"│ ▸ {sc('Title')}: <code>{title}</code>"
            f"{await_note}\n"
            f"│\n"
            f"│ {bsc('🌐 QUICK LANGUAGE TAGS')}\n"
            f"╰── <i>⚡ {bsc(BOT_NAME)} • {BOT_HANDLE}</i>"
        )

        rows = []
        # 3 language preset buttons per row
        for i in range(0, len(_LANG_PRESETS), 3):
            chunk = _LANG_PRESETS[i : i + 3]
            rows.append([
                btn(
                    f"{'✓ ' if (st.get('lang') or 'und') == code else ''}{name}",
                    callback_data=f"audiosel setlang {idx} {code}",
                    style="primary" if (st.get("lang") or "und") == code else None,
                )
                for name, code in chunk
            ])

        rows.append([
            btn("📝 Edit Title", callback_data=f"audiosel asktitle {idx}", style="primary"),
            btn("🧹 Clear Title", callback_data=f"audiosel clrtitle {idx}"),
        ])
        rows.append([
            btn("🎯 Keep Only This", callback_data=f"audiosel only {idx}", style="success"),
            btn("🗑 Delete Track" if is_kept else "✅ Restore Track", callback_data=f"audiosel toggle {idx}", style="danger" if is_kept else "success"),
        ])
        rows.append([
            btn("⬅️ Back to Tracks", callback_data="audiosel back"),
        ])
        return text, InlineKeyboardMarkup(rows)

    async def _render(self):
        if self.editing_idx is not None and self.editing_idx in self.aud_streams:
            text, kb = self._build_edit_view(self.editing_idx)
        else:
            self.editing_idx = None
            text, kb = self._build_main_view()

        if not self._reply:
            self._reply = await self.message.reply(text, reply_markup=kb, disable_web_page_preview=True)
        else:
            try:
                await self._reply.edit(text, reply_markup=kb, disable_web_page_preview=True)
            except MessageNotModified:
                pass

    async def handle_title_message(self, message) -> bool:
        """Consume a user's text reply when awaiting a custom track title."""
        if self.awaiting_title_idx is None:
            return False
        if not message.text or message.text.startswith("/"):
            return False
        idx = self.awaiting_title_idx
        self.awaiting_title_idx = None
        if idx in self.aud_streams:
            new_title = message.text.strip()[:80]
            self.aud_streams[idx]["title"] = new_title
            try:
                await message.delete()
            except Exception:
                pass
            await self._render()
            return True
        return False

    async def resolve_callback(self, query: CallbackQuery):
        parts = query.data.split()
        cmd = parts[1] if len(parts) > 1 else ""

        if cmd == "cancel":
            self._is_cancelled = True
            self.awaiting_title_idx = None
            self.event.set()
            await query.answer("🛑 Cancelled")
            return

        if cmd == "done":
            self.awaiting_title_idx = None
            self.event.set()
            await query.answer("✅ Processing with selected audio tracks...")
            return

        if cmd == "back":
            self.editing_idx = None
            self.awaiting_title_idx = None
            await query.answer()
            await self._render()
            return

        if cmd == "muteall":
            self.awaiting_title_idx = None
            for st in self.aud_streams.values():
                st["kept"] = False
            await query.answer("🔇 All audio tracks marked for removal!", show_alert=False)
            await self._render()
            return

        if cmd == "reset":
            self.awaiting_title_idx = None
            self.editing_idx = None
            self.aud_streams = copy.deepcopy(self._orig_streams)
            await query.answer("♻️ Reset all tracks to original!")
            await self._render()
            return

        if cmd == "page":
            try:
                self.page = int(parts[2])
            except Exception:
                self.page = 0
            await query.answer()
            await self._render()
            return

        try:
            target_idx = int(parts[2])
        except (IndexError, ValueError):
            await query.answer("Invalid track.", show_alert=True)
            return

        if target_idx not in self.aud_streams:
            await query.answer("Track not found.", show_alert=True)
            return

        aud_list = list(self.aud_streams.keys())
        pos = aud_list.index(target_idx)

        if cmd == "toggle":
            cur = self.aud_streams[target_idx].get("kept", True)
            self.aud_streams[target_idx]["kept"] = not cur
            await query.answer("✅ Track kept!" if not cur else "🗑 Track marked for deletion!")
        elif cmd == "up":
            if pos > 0:
                aud_list.insert(pos - 1, aud_list.pop(pos))
                self.aud_streams = {a: self.aud_streams[a] for a in aud_list}
                await query.answer("⬆️ Moved up")
            else:
                await query.answer("Already at top")
        elif cmd == "down":
            if pos < len(aud_list) - 1:
                aud_list.insert(pos + 1, aud_list.pop(pos))
                self.aud_streams = {a: self.aud_streams[a] for a in aud_list}
                await query.answer("⬇️ Moved down")
            else:
                await query.answer("Already at bottom")
        elif cmd == "def":
            aud_list.insert(0, aud_list.pop(pos))
            self.aud_streams = {a: self.aud_streams[a] for a in aud_list}
            self.aud_streams[target_idx]["kept"] = True
            await query.answer("⭐ Set as Default Track #1!")
        elif cmd == "edit":
            self.editing_idx = target_idx
            self.awaiting_title_idx = None
            await query.answer()
        elif cmd == "setlang":
            code = parts[3].lower() if len(parts) > 3 else "und"
            self.aud_streams[target_idx]["lang"] = code
            self.awaiting_title_idx = None
            await query.answer(f"🌐 Language set to {code.upper()}")
        elif cmd == "asktitle":
            self.editing_idx = target_idx
            self.awaiting_title_idx = target_idx
            await query.answer("📝 Now send the new title as a text message in chat!")
        elif cmd == "clrtitle":
            self.aud_streams[target_idx]["title"] = ""
            self.awaiting_title_idx = None
            await query.answer("🧹 Track title cleared!")
        elif cmd == "only":
            for k, st in self.aud_streams.items():
                st["kept"] = (k == target_idx)
            self.editing_idx = None
            self.awaiting_title_idx = None
            await query.answer(f"🎯 Keeping ONLY Track #{target_idx}!")
        else:
            await query.answer()

        if not self._is_cancelled:
            await self._render()
        else:
            self.event.set()
