from pyrogram import Client, filters

from .. import everyone, sudo_users
from ..utils.database.access_db import db
from ..utils.helper import check_chat


def _parse_id_list(raw: str) -> list:
    if not raw:
        return []
    return [tok for tok in str(raw).split() if tok.strip()]


@Client.on_message(filters.command("addchat"))
async def addchat(client, message):
    c = await check_chat(message, chat="Owner")
    if not c:
        return
    user_id = get_id(message)
    if user_id is None:
        await message.reply_text("<b>❌ Invalid chat/user ID.</b>\nUsage: <code>/addchat [id]</code> or reply to a user.")
        return

    auth_list = _parse_id_list(await db.get_chat())
    if user_id in everyone or str(user_id) in auth_list:
        await reply_already_auth(message)
        return

    auth_list.append(str(user_id))
    await db.set_chat(" ".join(auth_list))
    await message.reply_text(f"<b>✅ Added to Authorized Chats!</b>\n<b>• ID:</b> <code>{user_id}</code>")


@Client.on_message(filters.command("addsudo"))
async def addsudo(client, message):
    c = await check_chat(message, chat="Owner")
    if not c:
        return
    user_id = get_id(message)
    if user_id is None:
        await message.reply_text("<b>❌ Invalid user ID.</b>\nUsage: <code>/addsudo [id]</code> or reply to a user.")
        return

    sudo_list = _parse_id_list(await db.get_sudo())
    if user_id in sudo_users or str(user_id) in sudo_list:
        await reply_already_auth(message)
        return

    sudo_list.append(str(user_id))
    await db.set_sudo(" ".join(sudo_list))
    await message.reply_text(f"<b>🛡 Added to Sudo Users!</b>\n<b>• ID:</b> <code>{user_id}</code>")


@Client.on_message(filters.command("rmchat"))
async def rmchat(client, message):
    c = await check_chat(message, chat="Owner")
    if not c:
        return
    user_id = get_id(message)
    if user_id is None:
        await message.reply_text("<b>❌ Invalid chat/user ID.</b>")
        return

    auth_list = _parse_id_list(await db.get_chat())
    if str(user_id) in auth_list:
        auth_list = [x for x in auth_list if x != str(user_id)]
        await db.set_chat(" ".join(auth_list))
        await message.reply_text(f"<b>🗑 Removed from Authorized Chats!</b>\n<b>• ID:</b> <code>{user_id}</code>")
        return
    if user_id in everyone:
        await message.reply_text("<b>⚠️ This ID is set in config/env (EVERYONE_CHATS) and cannot be removed via command.</b>")
        return
    await message.reply_text("<b>ℹ️ Chat/User is not in the authorized list.</b>")


@Client.on_message(filters.command("rmsudo"))
async def rmsudo(client, message):
    c = await check_chat(message, chat="Owner")
    if not c:
        return
    user_id = get_id(message)
    if user_id is None:
        await message.reply_text("<b>❌ Invalid user ID.</b>")
        return

    sudo_list = _parse_id_list(await db.get_sudo())
    if str(user_id) in sudo_list:
        sudo_list = [x for x in sudo_list if x != str(user_id)]
        await db.set_sudo(" ".join(sudo_list))
        await message.reply_text(f"<b>🗑 Removed from Sudo Users!</b>\n<b>• ID:</b> <code>{user_id}</code>")
        return
    if user_id in sudo_users:
        await message.reply_text("<b>⚠️ This ID is set in config/env (SUDO_USERS) and cannot be removed via command.</b>")
        return
    await message.reply_text("<b>ℹ️ User is not in the sudo list.</b>")


async def reply_already_auth(message):
    if message.reply_to_message:
        await message.reply(text="<b>ℹ️ That user is already authorized.</b>")
    elif len(message.command) != 1:
        await message.reply(text="<b>ℹ️ That user/chat is already authorized.</b>")
    else:
        await message.reply(text="<b>ℹ️ This chat is already authorized.</b>")


def get_id(message):
    if message.reply_to_message and message.reply_to_message.from_user:
        return int(message.reply_to_message.from_user.id)
    if len(message.command) > 1:
        raw = message.command[1].strip()
        try:
            return int(raw)
        except ValueError:
            return None
    return int(message.chat.id)
