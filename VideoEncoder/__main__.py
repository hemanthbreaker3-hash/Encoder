import asyncio
import json
import time

import dns.resolver
from pyrogram import idle

from . import BOT_HANDLE, BOT_NAME, BOT_URL, LOGGER, app, botStartTime, data, log, port
from .utils.database.access_db import db

try:
    resolver = dns.resolver.Resolver(configure=True)
    for ns in ("8.8.8.8", "1.1.1.1"):
        if ns not in resolver.nameservers:
            resolver.nameservers.append(ns)
    dns.resolver.default_resolver = resolver
except Exception as e:
    LOGGER.warning(f"DNS resolver setup skipped: {e}")


async def _handle_health_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    try:
        await asyncio.wait_for(reader.read(1024), timeout=3.0)
        payload = json.dumps(
            {
                "status": "ok",
                "bot": BOT_NAME,
                "handle": BOT_HANDLE,
                "url": BOT_URL,
                "uptime_sec": int(time.time() - botStartTime),
                "active_tasks": len(data),
            }
        ).encode("utf-8")
        response = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: application/json\r\n"
            b"Connection: close\r\n"
            + f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii")
            + payload
        )
        writer.write(response)
        await writer.drain()
    except Exception:
        pass
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def _start_health_server():
    try:
        server = await asyncio.start_server(_handle_health_client, "0.0.0.0", port)
        LOGGER.info(f"{BOT_NAME} health server listening on 0.0.0.0:{port}")
        return server
    except Exception as e:
        LOGGER.warning(f"Could not start health server on port {port}: {e}")
        return None


async def main():
    health_server = await _start_health_server()

    # Verify MongoDB connection early
    try:
        await db.ping()
        LOGGER.info("Connected to MongoDB successfully.")
    except Exception as e:
        LOGGER.error(f"MongoDB connection failed: {e}")
        raise

    await app.start()
    me = await app.get_me()
    LOGGER.info(f"{BOT_NAME} Bot Started as @{me.username} (cbgram engine)!")

    # Resolve optional log channel (DB /panel value takes precedence over env)
    active_log = None
    try:
        active_log = await db.get_log_channel()
    except Exception:
        pass
    if active_log is None:
        active_log = log

    if active_log:
        try:
            await app.send_message(
                chat_id=int(active_log),
                text=(
                    f"<b>⚡ {BOT_NAME} Encoder Bot Started!</b>\n\n"
                    f"<b>• Bot:</b> @{me.username}\n"
                    f"<b>• Engine:</b> <code>cbgram + cbcrypto</code>\n"
                    f"<b>• Brand:</b> <a href='{BOT_URL}'>{BOT_NAME}</a> ({BOT_HANDLE})"
                ),
                disable_web_page_preview=True,
            )
        except Exception as e:
            LOGGER.warning(f"Could not send startup message to log channel ({active_log}): {e}")

    await idle()
    await app.stop()
    if health_server:
        health_server.close()
        await health_server.wait_closed()


if __name__ == "__main__":
    app.run(main())
