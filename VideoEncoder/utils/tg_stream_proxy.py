import asyncio
from collections import OrderedDict
import os
import re
import urllib.parse

from .. import LOGGER
from .user_session import TWO_GB_LIMIT_BYTES, get_user_client

# Official Telegram MTProto stream_media chunk size is 1 MiB (1,048,576 bytes)
TG_CHUNK_SIZE = 1024 * 1024
_MAX_CACHED_CHUNKS = 16


def _extract_media_meta(media_msg) -> tuple:
    for attr in ("video", "document", "audio", "animation"):
        obj = getattr(media_msg, attr, None)
        if obj:
            size = int(getattr(obj, "file_size", 0) or 0)
            fname = getattr(obj, "file_name", None) or f"stream_{getattr(media_msg, 'id', 0)}.mkv"
            mime = getattr(obj, "mime_type", None) or "application/octet-stream"
            dur = int(getattr(obj, "duration", 0) or 0)
            return size, fname, mime, dur
    return 0, f"stream_{getattr(media_msg, 'id', 0)}.mkv", "application/octet-stream", 0


class TelegramStreamProxy:
    """
    Zero-download local HTTP/1.1 206 Range streaming proxy backed directly by
    official Telegram MTProto `client.stream_media(message, offset=..., limit=...)`.

    Allows ffprobe, mediainfo, and ffmpeg to inspect headers, seek to MP4 moov atoms
    at EOF, extract HD screenshots, and cut lossless video samples directly from
    Telegram servers (up to 4GB via User Session) without downloading the full file.
    """

    def __init__(self, client, media_msg, max_cache_chunks: int = _MAX_CACHED_CHUNKS):
        self._bot_client = client
        self._orig_msg = media_msg
        self._stream_client = client
        self._target_msg = media_msg
        self._max_cache = max_cache_chunks
        self._cache: OrderedDict[int, bytes] = OrderedDict()
        self._cache_locks: dict[int, asyncio.Lock] = {}
        self._server = None
        self.url = ""
        self.file_size, self.file_name, self.mime_type, self.duration = _extract_media_meta(media_msg)
        self.bytes_fetched_from_tg = 0

    async def __aenter__(self) -> "TelegramStreamProxy":
        if self.file_size <= 0:
            raise RuntimeError("Cannot stream Telegram media: file size is 0 or missing.")

        # Automatically switch to User Session for >2GB files if configured
        if self.file_size >= TWO_GB_LIMIT_BYTES:
            uc = await get_user_client()
            if uc is not None:
                try:
                    chat_id = self._orig_msg.chat.id
                    msg_id = self._orig_msg.id
                    u_msg = await uc.get_messages(chat_id, msg_id)
                    if u_msg and (u_msg.video or u_msg.document or u_msg.audio or u_msg.animation):
                        self._stream_client = uc
                        self._target_msg = u_msg
                except Exception as e:
                    LOGGER.warning(f"User session stream lookup fallback to bot client: {e}")

        self._server = await asyncio.start_server(self._handle_http_client, "127.0.0.1", 0)
        sock = self._server.sockets[0]
        port = sock.getsockname()[1]
        safe_name = urllib.parse.quote(os.path.basename(self.file_name) or "media.mkv")
        self.url = f"http://127.0.0.1:{port}/{safe_name}"
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass
            self._server = None
        self._cache.clear()
        self._cache_locks.clear()

    def _put_cache(self, chunk_idx: int, data: bytes):
        self._cache[chunk_idx] = data
        self._cache.move_to_end(chunk_idx)
        while len(self._cache) > self._max_cache:
            self._cache.popitem(last=False)

    async def _fetch_single_chunk(self, chunk_idx: int) -> bytes:
        if chunk_idx in self._cache:
            self._cache.move_to_end(chunk_idx)
            return self._cache[chunk_idx]

        lock = self._cache_locks.setdefault(chunk_idx, asyncio.Lock())
        async with lock:
            if chunk_idx in self._cache:
                self._cache.move_to_end(chunk_idx)
                return self._cache[chunk_idx]
            buf = bytearray()
            async for part in self._stream_client.stream_media(
                self._target_msg,
                limit=1,
                offset=chunk_idx,
            ):
                if part:
                    buf.extend(part)
            data = bytes(buf)
            self.bytes_fetched_from_tg += len(data)
            if data:
                self._put_cache(chunk_idx, data)
            return data

    async def _handle_http_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            req_line = await asyncio.wait_for(reader.readline(), timeout=15)
            if not req_line:
                return
            parts = req_line.decode("latin-1", errors="replace").strip().split()
            if len(parts) < 2:
                return
            method = parts[0].upper()

            headers = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=15)
                if not line or line in (b"\r\n", b"\n"):
                    break
                decoded = line.decode("latin-1", errors="replace")
                if ":" in decoded:
                    k, v = decoded.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            total = self.file_size
            start = 0
            end = total - 1
            is_partial = False

            rng = headers.get("range", "")
            if rng.lower().startswith("bytes="):
                m = re.match(r"bytes=(\d*)-(\d*)", rng.strip(), re.IGNORECASE)
                if m:
                    s_str, e_str = m.group(1), m.group(2)
                    if s_str and e_str:
                        start = int(s_str)
                        end = min(int(e_str), total - 1)
                    elif s_str:
                        start = int(s_str)
                        end = total - 1
                    elif e_str:
                        suffix_len = int(e_str)
                        start = max(0, total - suffix_len)
                        end = total - 1
                    is_partial = True

            if start >= total or start > end:
                resp = (
                    f"HTTP/1.1 416 Range Not Satisfiable\r\n"
                    f"Content-Range: bytes */{total}\r\n"
                    f"Connection: close\r\n\r\n"
                )
                writer.write(resp.encode("latin-1"))
                await writer.drain()
                return

            content_len = (end - start) + 1
            if is_partial:
                resp_headers = (
                    f"HTTP/1.1 206 Partial Content\r\n"
                    f"Content-Type: {self.mime_type}\r\n"
                    f"Accept-Ranges: bytes\r\n"
                    f"Content-Range: bytes {start}-{end}/{total}\r\n"
                    f"Content-Length: {content_len}\r\n"
                    f"Connection: close\r\n\r\n"
                )
            else:
                resp_headers = (
                    f"HTTP/1.1 200 OK\r\n"
                    f"Content-Type: {self.mime_type}\r\n"
                    f"Accept-Ranges: bytes\r\n"
                    f"Content-Length: {content_len}\r\n"
                    f"Connection: close\r\n\r\n"
                )
            writer.write(resp_headers.encode("latin-1"))
            await writer.drain()

            if method == "HEAD":
                return

            first_chunk = start // TG_CHUNK_SIZE
            last_chunk = end // TG_CHUNK_SIZE
            cur_pos = start

            for c_idx in range(first_chunk, last_chunk + 1):
                if writer.is_closing():
                    break
                chunk_data = await self._fetch_single_chunk(c_idx)
                if not chunk_data:
                    break
                chunk_start_abs = c_idx * TG_CHUNK_SIZE
                slice_start = max(0, cur_pos - chunk_start_abs)
                slice_end = min(len(chunk_data), (end - chunk_start_abs) + 1)
                if slice_start >= slice_end:
                    break
                writer.write(chunk_data[slice_start:slice_end])
                await writer.drain()
                cur_pos += (slice_end - slice_start)
                if cur_pos > end:
                    break
        except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
            pass
        except Exception as e:
            LOGGER.debug(f"TelegramStreamProxy client error: {e}")
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
