import asyncio
import importlib
import json
import time

import dns.resolver
from pyrogram import filters, idle
from pyrogram.types import BotCommand

from . import (
    BOT_HANDLE,
    BOT_LOOP,
    BOT_NAME,
    BOT_URL,
    LOGGER,
    app,
    botStartTime,
    data,
    log,
    owner,
    port,
    sudo_users,
)
from .utils.database.access_db import db
from .utils.user_session import init_user_session_from_db, stop_user_session

try:
    resolver = dns.resolver.Resolver(configure=True)
    for ns in ("8.8.8.8", "1.1.1.1"):
        if ns not in resolver.nameservers:
            resolver.nameservers.append(ns)
    dns.resolver.default_resolver = resolver
except Exception as e:
    LOGGER.warning(f"DNS resolver setup skipped: {e}")

# Explicitly load every plugin module so all @app handlers are 100% registered
PLUGIN_MODULES = [
    "start",
    "panel",
    "auth",
    "encode",
    "settings",
    "status",
    "mytask",
    "queue",
    "thumbnail",
    "media_tools",
    "upload",
    "speed_test",
    "pyexec",
    "callbacks_",
]

BOT_COMMANDS = [
    BotCommand("start", "Start the bot & open quick menu"),
    BotCommand("help", "Show all commands & usage guide"),
    BotCommand("panel", "Admin Control Panel (Channels, Log, Branding)"),
    BotCommand("dl", "Encode/compress video (supports -en / -cm flags)"),
    BotCommand("en", "Encode to 1 or multiple qualities (e.g. 480p,720p)"),
    BotCommand("cm", "Compress to 1 or multiple qualities (e.g. 480p,720p)"),
    BotCommand("af", "Reorder audio tracks & encode"),
    BotCommand("ddl", "Encode from Direct Link or Google Drive"),
    BotCommand("batch", "Batch encode archive or folder"),
    BotCommand("mediainfo", "Inspect full technical MediaInfo of video/URL"),
    BotCommand("trim", "Lossless trim/cut video by start & end timestamps"),
    BotCommand("sample", "Generate fast preview sample clip (e.g. /sample 30)"),
    BotCommand("ss", "Generate HD screenshots album or 3x3 contact sheet"),
    BotCommand("extract", "Extract audio & subtitle tracks interactively"),
    BotCommand("rename", "Fast lossless remux & rename with thumbnail/metadata"),
    BotCommand("merge", "Merge multiple videos into one file (lossless/smart)"),
    BotCommand("addsub", "Soft-mux .srt/.ass subtitle into video (lossless)"),
    BotCommand("addaudio", "Add audio track into video with language tag"),
    BotCommand("settings", "Open interactive encoding settings"),
    BotCommand("vset", "View current encoding settings summary"),
    BotCommand("reset", "Reset your encoding settings to defaults"),
    BotCommand("thumb", "View, set, or delete custom thumbnail"),
    BotCommand("status", "Live system & active encoding status"),
    BotCommand("mytask", "View your active & queued tasks with live progress"),
    BotCommand("queue", "View & manage queued tasks"),
    BotCommand("stats", "Detailed server & bot statistics"),
    BotCommand("source", "Bot info & official channel links"),
    BotCommand("speedtest", "Run server network speedtest (Admin)"),
    BotCommand("vupload", "Upload local file as video (Admin)"),
    BotCommand("dupload", "Upload local file as document (Admin)"),
    BotCommand("gupload", "Upload local file to Google Drive (Admin)"),
    BotCommand("clean", "Clean temporary downloads & encodes (Admin)"),
    BotCommand("clear", "Purge pending queue tasks (Admin)"),
    BotCommand("logs", "Download bot log file (Admin)"),
    BotCommand("addchat", "Authorize a chat or user (Owner)"),
    BotCommand("rmchat", "Remove authorized chat or user (Owner)"),
    BotCommand("addsudo", "Add a sudo admin (Owner)"),
    BotCommand("rmsudo", "Remove a sudo admin (Owner)"),
    BotCommand("restart", "Restart the bot (Admin)"),
    BotCommand("update", "Pull updates & restart bot (Admin)"),
]

_runtime_info = {
    "username": None,
    "plugins_loaded": 0,
    "commands_registered": 0,
    "mongodb": "connecting",
}


@app.on_message(filters.regex(r"^/"), group=-1)
async def _log_incoming_command(_, message):
    uid = message.from_user.id if message.from_user else None
    cid = message.chat.id if message.chat else None
    cmd = (message.text or "").split()[0] if message.text else ""
    LOGGER.info(f"Incoming command {cmd} from user={uid} chat={cid}")


def _load_all_plugins():
    loaded = 0
    for mod_name in PLUGIN_MODULES:
        try:
            importlib.import_module(f"{__package__}.plugins.{mod_name}")
            loaded += 1
        except Exception as e:
            LOGGER.exception(f"Failed to load plugin '{mod_name}': {e}")
    _runtime_info["plugins_loaded"] = loaded
    LOGGER.info(f"Loaded {loaded}/{len(PLUGIN_MODULES)} {BOT_NAME} plugins successfully.")
    return loaded


async def _handle_health_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    try:
        await asyncio.wait_for(reader.read(1024), timeout=3.0)
        payload = json.dumps(
            {
                "status": "ok",
                "bot": BOT_NAME,
                "username": _runtime_info["username"],
                "handle": BOT_HANDLE,
                "url": BOT_URL,
                "plugins_loaded": _runtime_info["plugins_loaded"],
                "commands_registered": _runtime_info["commands_registered"],
                "mongodb": _runtime_info["mongodb"],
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


async def _notify_startup(me):
    startup_text = (
        f"<b>⚡ {BOT_NAME} Encoder Bot Started!</b>\n\n"
        f"<b>• Bot:</b> @{me.username}\n"
        f"<b>• Engine:</b> <code>cbgram + cbcrypto</code>\n"
        f"<b>• Commands:</b> <code>{len(BOT_COMMANDS)}</code> registered\n"
        f"<b>• Quick Controls:</b> Send /panel or /help\n"
        f"<b>• Brand:</b> <a href='{BOT_URL}'>{BOT_NAME}</a> ({BOT_HANDLE})"
    )

    # Collect all Owners + Env Sudo Admins + DB Sudo Admins + Optional Log Channel
    recipients = []
    for uid in list(owner) + list(sudo_users):
        if uid not in recipients:
            recipients.append(int(uid))

    try:
        db_sudo_raw = await db.get_sudo() or ""
        for tok in db_sudo_raw.replace(",", " ").split():
            try:
                uid = int(tok)
                if uid not in recipients:
                    recipients.append(uid)
            except ValueError:
                pass
    except Exception as e:
        LOGGER.warning(f"Could not read DB sudo admins for startup notify: {e}")

    try:
        active_log = await db.get_log_channel()
    except Exception:
        active_log = None
    if active_log is None:
        active_log = log
    if active_log and int(active_log) not in recipients:
        recipients.append(int(active_log))

    sent_count = 0
    for chat_id in recipients:
        try:
            await app.send_message(
                chat_id=chat_id,
                text=startup_text,
                disable_web_page_preview=True,
            )
            sent_count += 1
        except Exception as e:
            LOGGER.warning(f"Could not send startup message to {chat_id}: {e}")
    LOGGER.info(f"Sent startup notification to {sent_count}/{len(recipients)} admin/owner/log target(s).")


async def main():
    _load_all_plugins()

    # 1. Verify MongoDB connection BEFORE opening health server
    try:
        await db.ping()
        _runtime_info["mongodb"] = "connected"
        LOGGER.info("Connected to MongoDB successfully.")
    except Exception as e:
        LOGGER.error(f"MongoDB connection failed: {e}")
        raise

    # 2. Start cbgram Telegram client
    await app.start()
    me = await app.get_me()
    _runtime_info["username"] = me.username
    LOGGER.info(f"{BOT_NAME} Bot Started as @{me.username} (cbgram engine)! Owner IDs: {owner}")

    # 2b. Initialize saved cbgram User Session (4GB uploads) if configured
    await init_user_session_from_db()

    # 3. Register all commands in Telegram's bot command menu
    try:
        await app.set_bot_commands(BOT_COMMANDS)
        _runtime_info["commands_registered"] = len(BOT_COMMANDS)
        LOGGER.info(f"Registered {len(BOT_COMMANDS)} bot commands in Telegram.")
    except Exception as e:
        LOGGER.warning(f"Could not register bot commands: {e}")

    # 4. Notify all owners, sudo admins, and optional log channel
    await _notify_startup(me)

    # 5. Start health server ONLY after MongoDB + Telegram + commands are live
    health_server = await _start_health_server()

    try:
        await idle()
    finally:
        await stop_user_session()
        await app.stop()
        if health_server:
            health_server.close()
            await health_server.wait_closed()


if __name__ == "__main__":
    loop = getattr(app, "loop", None) or BOT_LOOP
    if loop.is_closed():
        loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(main())
