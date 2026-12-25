import re

from pyrogram.types import InlineKeyboardButton

_SC_MAP = str.maketrans(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ",
)

# Preserve HTML tags, entities, URLs, @handles, {placeholders}, and /commands verbatim
_SKIP_RE = re.compile(
    r"(<[^>]+>|&[a-zA-Z0-9#]+;|https?://\S+|@[A-Za-z0-9_]+|\{[a-zA-Z0-9_]+\}|(?<!\w)/[a-zA-Z0-9_]+)"
)


def sc(text: str) -> str:
    """Convert plain ASCII letters to crisp tiny Unicode Small Caps, preserving emojis, digits, tags, URLs, @handles, {vars} & /cmds."""
    if not text:
        return ""
    parts = _SKIP_RE.split(str(text))
    out = []
    for i, part in enumerate(parts):
        if i % 2 == 1:
            out.append(part)
        else:
            out.append(part.translate(_SC_MAP))
    return "".join(out)


def bsc(text: str) -> str:
    """Bold tiny small-caps HTML span."""
    return f"<b>{sc(text)}</b>"


def btn(text: str, callback_data: str = None, url: str = None) -> InlineKeyboardButton:
    """Create an InlineKeyboardButton with crisp tiny small-caps styling."""
    styled = sc(text)
    if url is not None:
        return InlineKeyboardButton(styled, url=url)
    return InlineKeyboardButton(styled, callback_data=callback_data)
