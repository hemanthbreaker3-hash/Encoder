import asyncio
from asyncio import Event, wait_for
from time import time

from pyrogram.errors import MessageNotModified
from pyrogram.types import CallbackQuery

from .. import BOT_HANDLE, BOT_NAME, LOGGER
from ..utils.button_maker import ButtonMaker
from ..utils.display_progress import TimeFormatter

# Global registry for active sessions
sessions = {}


class AudioSelect:
    def __init__(self, client, message):
        self._is_cancelled = False
        self._reply = None
        self._time = time()
        self.client = client
        self.message = message
        self.aud_streams = {}
        self.event = Event()
        self.streams = -1
        self.stream_view_msg = None

    async def get_buttons(self, streams):
        self.streams = streams
        for stream in self.streams:
            if stream.get("codec_type") == "audio":
                index = stream.get("index")
                tags = stream.get("tags", {})
                self.aud_streams[index] = {
                    "map": index,
                    "title": tags.get("title"),
                    "lang": tags.get("language"),
                }

        if not self.aud_streams or len(self.aud_streams) < 2:
            LOGGER.info("AudioSelect: Not enough audio streams")
            return -1, -1

        user_id = self.message.from_user.id
        sessions[user_id] = self
        LOGGER.info(f"AudioSelect: Registered session for user {user_id}")

        try:
            await self._send_message()
            await wait_for(self.event.wait(), timeout=180)
        except asyncio.TimeoutError:
            LOGGER.warning("AudioSelect: Timeout")
            self._is_cancelled = True
        finally:
            sessions.pop(user_id, None)

        if self._is_cancelled:
            if self._reply:
                try:
                    await self._reply.edit(f"<b>🛑 {BOT_NAME} — Audio selection cancelled!</b>")
                except Exception:
                    pass
            if self.stream_view_msg:
                try:
                    await self.stream_view_msg.delete()
                except Exception:
                    pass
            return -1, -1

        for m in (self._reply, self.stream_view_msg):
            if m:
                try:
                    await m.delete()
                except Exception:
                    pass

        maps = [i["map"] for i in self.aud_streams.values()]
        LOGGER.info(f"AudioSelect: Returning maps {maps}")
        return maps, self.aud_streams

    async def _send_message(self):
        buttons = ButtonMaker()
        text = (
            f"<b>🎛 {BOT_NAME} — Audio Track Selector</b>\n\n"
            f"<b>• Detected Audio Streams:</b> <code>{len(self.aud_streams)}</code>\n"
            f"Use ▲ / ⇅ / ▼ to reorder tracks (top track becomes Default).\n\n"
            f"<i>⚡ {BOT_NAME} • {BOT_HANDLE}</i>"
        )
        for index, stream in self.aud_streams.items():
            label = f"{stream['lang'] or 'und'} | {stream['title'] or 'Track ' + str(index)}"
            buttons.button_data(label[:28], f"audiosel none {index}")
            buttons.button_data("▲", f"audiosel up {index}")
            buttons.button_data("⇅", f"audiosel swap {index}")
            buttons.button_data("▼", f"audiosel down {index}")
        buttons.button_data("✅ Done", "audiosel done", "footer")
        buttons.button_data("🛑 Cancel", "audiosel cancel", "footer")

        if not self._reply:
            self._reply = await self.message.reply(text, reply_markup=buttons.build_menu(4))
        else:
            try:
                await self._reply.edit(text, reply_markup=buttons.build_menu(4))
            except MessageNotModified:
                pass
        await self._create_streams_view()

    async def _create_streams_view(self):
        remaining = max(0, 180 - (time() - self._time))
        text = f"<b>📋 {BOT_NAME} — Current Track Order</b>\n"
        for pos, (_index, stream) in enumerate(self.aud_streams.items(), start=1):
            badge = "⭐ Default" if pos == 1 else f"#{pos}"
            text += f"\n<b>{badge}:</b> <code>{stream['lang'] or 'und'}</code> | {stream['title'] or 'No Title'}"
        text += f"\n\n<b>⏱ Time Left:</b> <code>{TimeFormatter(remaining)}</code>"

        if self.stream_view_msg:
            try:
                await self.stream_view_msg.edit(text)
            except MessageNotModified:
                pass
            except Exception:
                pass
        else:
            self.stream_view_msg = await self.message.reply(text)

    async def resolve_callback(self, query: CallbackQuery):
        parts = query.data.split()
        cmd = parts[1] if len(parts) > 1 else ""

        if cmd == "cancel":
            self._is_cancelled = True
            self.event.set()
            await query.answer("Cancelled")
            return
        if cmd == "done":
            self.event.set()
            await query.answer("Starting encode...")
            return
        if cmd == "none":
            await query.answer("Use ▲ / ⇅ / ▼ buttons to move this track.")
            return

        await query.answer()

        try:
            target_idx = int(parts[2])
        except (IndexError, ValueError):
            LOGGER.error("AudioSelect: Invalid index in callback data")
            return

        aud_list = list(self.aud_streams.keys())
        if target_idx not in aud_list:
            return

        pos = aud_list.index(target_idx)
        if cmd == "swap" and pos != 0:
            aud_list[pos], aud_list[pos - 1] = aud_list[pos - 1], aud_list[pos]
        elif cmd == "up" and pos != 0:
            aud_list.insert(pos - 1, aud_list.pop(pos))
        elif cmd == "down" and pos != len(aud_list) - 1:
            aud_list.insert(pos + 1, aud_list.pop(pos))

        self.aud_streams = {aud: self.aud_streams[aud] for aud in aud_list}

        if not self._is_cancelled:
            await self._send_message()
        else:
            self.event.set()
