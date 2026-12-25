import html

from pyrogram import Client
from pyrogram.types import Message

from ... import BOT_NAME, LOGGER, log
from .access_db import db


async def AddUserToDatabase(bot: Client, cmd: Message):
    if not cmd or not cmd.from_user:
        return
    if not await db.is_user_exist(cmd.from_user.id):
        await db.add_user(cmd.from_user.id)
        active_log = await db.get_log_channel()
        if active_log is None:
            active_log = log
        if active_log is not None:
            try:
                me = await bot.get_me()
                first_name = html.escape(cmd.from_user.first_name or "User")
                await bot.send_message(
                    int(active_log),
                    f"<b>👤 New User — {BOT_NAME}</b>\n\n"
                    f"• <a href='tg://user?id={cmd.from_user.id}'>{first_name}</a> "
                    f"(<code>{cmd.from_user.id}</code>) started @{me.username}!",
                )
            except Exception as e:
                LOGGER.warning(f"Failed to log new user to log channel: {e}")
