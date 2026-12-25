from pyrogram import filters

from .. import app, everyone, owner, sudo_users
from ..utils.database.access_db import db
from ..utils.helper import check_chat


def _parse_id_list(raw: str) -> list:
    if not raw:
        return []
    seen = []
    for tok in str(raw).replace(",", " ").split():
        tok = tok.strip()
        if tok and tok not in seen:
            seen.append(tok)
    return seen


def _extract_ids(message) -> list:
    if message.reply_to_message and message.reply_to_message.from_user:
        return [int(message.reply_to_message.from_user.id)]
    if len(message.command) > 1:
        ids = []
        for tok in " ".join(message.command[1:]).replace(",", " ").split():
            try:
                ids.append(int(tok))
            except ValueError:
                pass
        return ids
    return [int(message.chat.id)]


@app.on_message(filters.command("addchat"))
async def addchat(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    ids = _extract_ids(message)
    if not ids:
        await message.reply_text("<b>❌ Invalid chat/user ID.</b>\nUsage: <code>/addchat [id1 id2 ...]</code> or reply to a user.")
        return

    auth_list = _parse_id_list(await db.get_chat())
    added = []
    for uid in ids:
        if uid not in everyone and str(uid) not in auth_list:
            auth_list.append(str(uid))
            added.append(str(uid))

    if not added:
        await message.reply_text("<b>ℹ️ Already authorized.</b>")
        return

    await db.set_chat(" ".join(auth_list))
    await message.reply_text(
        f"<b>✅ Added to Authorized Chats!</b>\n"
        f"<b>• Added:</b> <code>{', '.join(added)}</code>\n"
        f"<b>• Total DB Auth Chats:</b> <code>{len(auth_list)}</code>"
    )


@app.on_message(filters.command("addsudo"))
async def addsudo(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    ids = _extract_ids(message)
    if not ids:
        await message.reply_text("<b>❌ Invalid user ID.</b>\nUsage: <code>/addsudo [id1 id2 ...]</code> or reply to a user.")
        return

    sudo_list = _parse_id_list(await db.get_sudo())
    added = []
    for uid in ids:
        if uid not in owner and uid not in sudo_users and str(uid) not in sudo_list:
            sudo_list.append(str(uid))
            added.append(str(uid))

    if not added:
        await message.reply_text("<b>ℹ️ Already an Admin/Owner.</b>")
        return

    await db.set_sudo(" ".join(sudo_list))
    await message.reply_text(
        f"<b>🛡 Added to Admins!</b>\n"
        f"<b>• Added:</b> <code>{', '.join(added)}</code>\n"
        f"<b>• Total DB Admins:</b> <code>{len(sudo_list)}</code>"
    )


@app.on_message(filters.command("rmchat"))
async def rmchat(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    ids = _extract_ids(message)
    if not ids:
        await message.reply_text("<b>❌ Invalid chat/user ID.</b>")
        return

    rm_set = {str(x) for x in ids}
    auth_list = _parse_id_list(await db.get_chat())
    removed = [x for x in auth_list if x in rm_set]
    if removed:
        auth_list = [x for x in auth_list if x not in rm_set]
        await db.set_chat(" ".join(auth_list))
        await message.reply_text(
            f"<b>🗑 Removed from Authorized Chats!</b>\n<b>• Removed:</b> <code>{', '.join(removed)}</code>"
        )
        return
    if any(x in everyone for x in ids):
        await message.reply_text("<b>⚠️ That ID is set in config/env (EVERYONE_CHATS) and cannot be removed via command.</b>")
        return
    await message.reply_text("<b>ℹ️ Chat/User is not in the authorized list.</b>")


@app.on_message(filters.command("rmsudo"))
async def rmsudo(client, message):
    c = await check_chat(message, chat="Sudo")
    if not c:
        return
    ids = _extract_ids(message)
    if not ids:
        await message.reply_text("<b>❌ Invalid user ID.</b>")
        return

    rm_set = {str(x) for x in ids if x not in owner}
    sudo_list = _parse_id_list(await db.get_sudo())
    removed = [x for x in sudo_list if x in rm_set]
    if removed:
        sudo_list = [x for x in sudo_list if x not in rm_set]
        await db.set_sudo(" ".join(sudo_list))
        await message.reply_text(
            f"<b>🗑 Removed from Admins!</b>\n<b>• Removed:</b> <code>{', '.join(removed)}</code>"
        )
        return
    if any(x in owner for x in ids):
        await message.reply_text("<b>👑 Owner IDs are protected and cannot be removed.</b>")
        return
    if any(x in sudo_users for x in ids):
        await message.reply_text("<b>⚠️ That ID is set in config/env (SUDO_USERS) and cannot be removed via command.</b>")
        return
    await message.reply_text("<b>ℹ️ User is not in the DB admins list.</b>")
