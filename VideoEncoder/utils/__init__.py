from .lk21_patch import *  # noqa: F401, F403  MUST BE FIRST LINE

from pyrogram import Client, filters
from pyrogram.errors import RPCError

from .. import app, BOT_HANDLE, BOT_NAME, BOT_URL, LOGGER
from . import (  # noqa: F401
    direct_link_generator,
    display_progress,
    encoding,
    helper,
    settings,
    tasks,
)

LOGGER.info(f"Imported {BOT_NAME} Utils!")

sauce = (
    f"<b>⚡ {BOT_NAME} — Video Encoder Bot</b>\n\n"
    f"A high-performance Telegram bot for compressing, encoding, watermarking, "
    f"and remuxing videos using FFmpeg &amp; cbgram + cbcrypto.\n\n"
    f"<b>👑 Brand:</b> {BOT_NAME}\n"
    f"<b>📢 Channel:</b> <a href='{BOT_URL}'>{BOT_HANDLE}</a>\n"
    f"<b>🔗 Link:</b> <a href='{BOT_URL}'>{BOT_URL}</a>"
)


@app.on_message(filters.command("source"))
async def g_s(_, message):
    try:
        await message.reply(
            text=sauce,
            reply_markup=helper.output,
            disable_web_page_preview=True,
        )
    except RPCError:
        pass
