import asyncio
import functools
import inspect
import logging
import os
import re
import types
from typing import Any, Dict, Optional

import httpx
from pyrogram import enums
from pyrogram.errors import FloodWait, MessageNotModified
from pyrogram.types import Chat, InlineKeyboardButton, InlineKeyboardMarkup, Message, User

LOGGER = logging.getLogger(__name__)

_SC_MAP = str.maketrans(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ",
)

# Preserve HTML tags, entities, URLs, @handles, {placeholders}, and /commands verbatim
_SKIP_RE = re.compile(
    r"(<[^>]+>|&[a-zA-Z0-9#]+;|https?://\S+|@[A-Za-z0-9_]+|\{[a-zA-Z0-9_]+\}|(?<!\w)/[a-zA-Z0-9_]+)"
)

_DANGER_HINTS = (
    "cancel",
    "close",
    "delete",
    "remove",
    "clear",
    "reset",
    "stop",
    "restart",
    "disable",
    "purge",
    "rm_",
    "del_",
    "clr_",
    "closemeh",
    "🛑",
    "❌",
    "✖",
    "🗑",
    "🔥",
    "🔴",
)

_SUCCESS_HINTS = (
    "add ",
    "add_",
    "enable",
    "save",
    "confirm",
    "done",
    "apply",
    "backup",
    "export",
    "authorize",
    "auth_this",
    "set / replace",
    "set_thumb",
    "set_log",
    "refresh",
    "start",
    "upload",
    "import",
    "➕",
    "✅",
    "🟢",
    "💾",
    "📌",
)

_HTTP_CLIENTS: Dict[int, httpx.AsyncClient] = {}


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


def infer_button_style(
    text: str,
    callback_data: Optional[str] = None,
    url: Optional[str] = None,
) -> str:
    """
    Always return a valid Telegram native button style ('primary', 'success', or 'danger'):
      - 'danger'  (red)   -> destructive / stop / close / delete / OFF toggles
      - 'success' (green) -> positive / add / confirm / refresh / backup / ON toggles
      - 'primary' (blue)  -> main actions / navigation / settings / links
    """
    raw_t = (text or "").strip()
    low_t = raw_t.lower()
    low_cb = (callback_data or "").lower() if isinstance(callback_data, str) else ""
    combined = f"{low_t} {low_cb}"

    if " off" in low_t or low_t.endswith("off") or "disabled" in low_t or "❌" in raw_t or "🔴" in raw_t:
        return "danger"
    if " on" in low_t or low_t.endswith("on") or "enabled" in low_t or "✅" in raw_t or "🟢" in raw_t:
        return "success"

    for hint in _DANGER_HINTS:
        if hint in combined:
            return "danger"

    for hint in _SUCCESS_HINTS:
        if hint in combined:
            return "success"

    return "primary"


def btn(
    text: str,
    callback_data: Optional[str] = None,
    url: Optional[str] = None,
    style: Optional[str] = None,
) -> InlineKeyboardButton:
    """
    Create an InlineKeyboardButton with crisp tiny small-caps text and tagged native
    Telegram color style ('primary' | 'success' | 'danger').
    """
    styled_text = sc(text)
    chosen_style = (style or infer_button_style(text, callback_data=callback_data, url=url)).lower()
    if chosen_style not in ("primary", "success", "danger"):
        chosen_style = "primary"

    if url is not None:
        button = InlineKeyboardButton(styled_text, url=url)
    else:
        button = InlineKeyboardButton(styled_text, callback_data=callback_data)

    setattr(button, "_btn_style", chosen_style)
    return button


def _serialize_inline_markup(reply_markup: Any) -> Optional[Dict[str, Any]]:
    """Convert a Pyrogram/cbgram InlineKeyboardMarkup into Telegram Bot API JSON with native `style`."""
    if not isinstance(reply_markup, InlineKeyboardMarkup):
        return None
    rows = getattr(reply_markup, "inline_keyboard", None)
    if not rows:
        return None

    out_rows = []
    for row in rows:
        out_row = []
        for b in row:
            item: Dict[str, Any] = {"text": str(getattr(b, "text", "") or "")}
            b_url = getattr(b, "url", None)
            b_cb = getattr(b, "callback_data", None)
            if isinstance(b_cb, bytes):
                b_cb = b_cb.decode("utf-8", errors="replace")

            if b_url is not None:
                item["url"] = b_url
            elif b_cb is not None:
                item["callback_data"] = str(b_cb)
            elif getattr(b, "switch_inline_query", None) is not None:
                item["switch_inline_query"] = b.switch_inline_query
            elif getattr(b, "switch_inline_query_current_chat", None) is not None:
                item["switch_inline_query_current_chat"] = b.switch_inline_query_current_chat
            elif getattr(b, "web_app", None) is not None:
                wa = b.web_app
                item["web_app"] = {"url": getattr(wa, "url", str(wa))}

            style = getattr(b, "_btn_style", None) or infer_button_style(
                item["text"], callback_data=b_cb, url=b_url
            )
            if style in ("primary", "success", "danger"):
                item["style"] = style
            out_row.append(item)
        if out_row:
            out_rows.append(out_row)

    return {"inline_keyboard": out_rows} if out_rows else None


def _get_http_client() -> httpx.AsyncClient:
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    http = _HTTP_CLIENTS.get(loop_id)
    if http is None or http.is_closed:
        http = httpx.AsyncClient(
            timeout=httpx.Timeout(25.0, connect=10.0),
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )
        _HTTP_CLIENTS[loop_id] = http
    return http


async def _bot_api_request(bot_token: str, method: str, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Send a JSON request to Telegram's official Bot API (supports native `style` on all buttons)."""
    url = f"https://api.telegram.org/bot{bot_token}/{method}"
    http = _get_http_client()
    resp = await http.post(url, json=payload)
    data = resp.json()

    if data.get("ok"):
        return data.get("result")

    err_code = data.get("error_code", 0)
    desc = str(data.get("description") or "")
    low_desc = desc.lower()

    if "message is not modified" in low_desc:
        raise MessageNotModified()

    if err_code == 429:
        retry_after = int((data.get("parameters") or {}).get("retry_after") or 5)
        try:
            raise FloodWait(value=retry_after)
        except TypeError:
            raise FloodWait(retry_after)

    LOGGER.warning(f"Bot API {method} failed ({err_code}): {desc}")
    return None


def _resolve_parse_mode(client: Any, parse_mode: Any) -> Optional[str]:
    pm = parse_mode if parse_mode is not None else getattr(client, "parse_mode", None)
    if pm is None:
        return "HTML"
    if pm == enums.ParseMode.DISABLED or str(pm).lower().endswith("disabled"):
        return None
    if pm == enums.ParseMode.MARKDOWN or str(pm).lower().endswith("markdown"):
        return "Markdown"
    return "HTML"


def _chat_type_enum(raw_type: str):
    mapping = {
        "private": getattr(enums.ChatType, "PRIVATE", None),
        "group": getattr(enums.ChatType, "GROUP", None),
        "supergroup": getattr(enums.ChatType, "SUPERGROUP", None),
        "channel": getattr(enums.ChatType, "CHANNEL", None),
    }
    return mapping.get((raw_type or "").lower())


def _safe_construct(cls, **kwargs):
    """Filter kwargs against cls.__init__ signature so Pyrogram/cbgram fork differences never crash."""
    try:
        sig = inspect.signature(cls.__init__)
        params = sig.parameters
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if not has_varkw:
            kwargs = {k: v for k, v in kwargs.items() if k in params}
    except Exception:
        pass
    return cls(**kwargs)


def _build_pyro_message(
    client: Any,
    res: Dict[str, Any],
    fallback_chat_id: Any,
    reply_markup: Any = None,
) -> Message:
    """Wrap a Bot API Message dict into a bound cbgram/pyrogram Message object."""
    chat_data = res.get("chat") or {}
    chat_id = chat_data.get("id", fallback_chat_id)
    chat_obj = _safe_construct(
        Chat,
        id=chat_id,
        type=_chat_type_enum(chat_data.get("type", "")),
        title=chat_data.get("title"),
        username=chat_data.get("username"),
        first_name=chat_data.get("first_name"),
        last_name=chat_data.get("last_name"),
        client=client,
    )
    chat_obj._client = client

    from_data = res.get("from")
    from_user = None
    if isinstance(from_data, dict) and from_data.get("id"):
        from_user = _safe_construct(
            User,
            id=from_data["id"],
            is_bot=bool(from_data.get("is_bot", True)),
            first_name=from_data.get("first_name") or "",
            last_name=from_data.get("last_name"),
            username=from_data.get("username"),
            client=client,
        )
        from_user._client = client

    msg = _safe_construct(
        Message,
        id=int(res.get("message_id", 0)),
        from_user=from_user,
        chat=chat_obj,
        text=res.get("text"),
        caption=res.get("caption"),
        reply_markup=reply_markup,
        client=client,
    )
    msg._client = client
    return msg


def _extract_reply_to_id(kwargs: Dict[str, Any]) -> Optional[int]:
    rtid = kwargs.get("reply_to_message_id")
    if rtid:
        return int(rtid)
    rp = kwargs.get("reply_parameters")
    if rp is not None and getattr(rp, "message_id", None):
        return int(rp.message_id)
    return None


def _is_preview_disabled(kwargs: Dict[str, Any]) -> bool:
    if kwargs.get("disable_web_page_preview"):
        return True
    lpo = kwargs.get("link_preview_options")
    if lpo is not None and getattr(lpo, "is_disabled", False):
        return True
    return False


def install_bot_api_colored_buttons(client: Any, bot_token: str) -> None:
    """
    Hook cbgram/pyrogram Client methods (properly bound via types.MethodType) so every
    InlineKeyboardMarkup renders with 100% native Telegram colored buttons
    (`style`: primary/success/danger) via Bot API, while preserving full 2GB cbgram+cbcrypto
    MTProto media upload speeds.
    """
    if not bot_token or getattr(client, "_colored_buttons_installed", False):
        return
    setattr(client, "_colored_buttons_installed", True)

    orig_send_message = client.send_message
    orig_edit_message_text = client.edit_message_text
    orig_edit_reply_markup = client.edit_message_reply_markup
    orig_send_photo = client.send_photo
    orig_send_video = client.send_video
    orig_send_document = client.send_document

    async def _apply_markup_post_send(sent_msg, rm):
        if sent_msg is None:
            return sent_msg
        serialized = _serialize_inline_markup(rm)
        if serialized is None:
            return sent_msg
        try:
            cid = sent_msg.chat.id if getattr(sent_msg, "chat", None) else None
            mid = getattr(sent_msg, "id", None)
            if cid and mid:
                await _bot_api_request(
                    bot_token,
                    "editMessageReplyMarkup",
                    {"chat_id": cid, "message_id": int(mid), "reply_markup": serialized},
                )
        except Exception as e:
            LOGGER.warning(f"Post-send colored markup skipped: {e}")
        return sent_msg

    @functools.wraps(orig_send_message)
    async def _send_message(self, chat_id, text, *args, **kwargs):
        rm = kwargs.get("reply_markup")
        serialized = _serialize_inline_markup(rm)
        if serialized is not None and not args and isinstance(chat_id, (int, str)):
            payload: Dict[str, Any] = {
                "chat_id": chat_id,
                "text": str(text),
                "reply_markup": serialized,
            }
            pm = _resolve_parse_mode(self, kwargs.get("parse_mode"))
            if pm:
                payload["parse_mode"] = pm
            if _is_preview_disabled(kwargs):
                payload["link_preview_options"] = {"is_disabled": True}
            if kwargs.get("disable_notification"):
                payload["disable_notification"] = True
            rtid = _extract_reply_to_id(kwargs)
            if rtid:
                payload["reply_parameters"] = {
                    "message_id": rtid,
                    "allow_sending_without_reply": True,
                }
            if kwargs.get("message_thread_id"):
                payload["message_thread_id"] = int(kwargs["message_thread_id"])
            try:
                res = await _bot_api_request(bot_token, "sendMessage", payload)
                if isinstance(res, dict):
                    return _build_pyro_message(self, res, chat_id, reply_markup=rm)
            except (FloodWait, MessageNotModified):
                raise
            except Exception as e:
                LOGGER.warning(f"Bot API sendMessage fallback to cbgram: {e}")
        sent = await orig_send_message(chat_id, text, *args, **kwargs)
        if serialized is not None:
            return await _apply_markup_post_send(sent, rm)
        return sent

    @functools.wraps(orig_edit_message_text)
    async def _edit_message_text(self, chat_id, message_id, text, *args, **kwargs):
        rm = kwargs.get("reply_markup")
        serialized = _serialize_inline_markup(rm)
        if serialized is not None and not args and isinstance(chat_id, (int, str)):
            payload: Dict[str, Any] = {
                "chat_id": chat_id,
                "message_id": int(message_id),
                "text": str(text),
                "reply_markup": serialized,
            }
            pm = _resolve_parse_mode(self, kwargs.get("parse_mode"))
            if pm:
                payload["parse_mode"] = pm
            if _is_preview_disabled(kwargs):
                payload["link_preview_options"] = {"is_disabled": True}
            try:
                res = await _bot_api_request(bot_token, "editMessageText", payload)
                if isinstance(res, dict):
                    return _build_pyro_message(self, res, chat_id, reply_markup=rm)
            except (FloodWait, MessageNotModified):
                raise
            except Exception as e:
                LOGGER.warning(f"Bot API editMessageText fallback to cbgram: {e}")
        edited = await orig_edit_message_text(chat_id, message_id, text, *args, **kwargs)
        if serialized is not None:
            return await _apply_markup_post_send(edited, rm)
        return edited

    @functools.wraps(orig_edit_reply_markup)
    async def _edit_reply_markup(self, chat_id, message_id, reply_markup=None, *args, **kwargs):
        serialized = _serialize_inline_markup(reply_markup)
        if serialized is not None and not args and isinstance(chat_id, (int, str)):
            payload: Dict[str, Any] = {
                "chat_id": chat_id,
                "message_id": int(message_id),
                "reply_markup": serialized,
            }
            try:
                res = await _bot_api_request(bot_token, "editMessageReplyMarkup", payload)
                if isinstance(res, dict):
                    return _build_pyro_message(self, res, chat_id, reply_markup=reply_markup)
            except (FloodWait, MessageNotModified):
                raise
            except Exception as e:
                LOGGER.warning(f"Bot API editMessageReplyMarkup fallback to cbgram: {e}")
        return await orig_edit_reply_markup(chat_id, message_id, reply_markup=reply_markup, *args, **kwargs)

    @functools.wraps(orig_send_photo)
    async def _send_photo(self, chat_id, photo, *args, **kwargs):
        rm = kwargs.get("reply_markup")
        serialized = _serialize_inline_markup(rm)
        if (
            serialized is not None
            and not args
            and isinstance(chat_id, (int, str))
            and isinstance(photo, str)
            and not os.path.exists(photo)
        ):
            payload: Dict[str, Any] = {
                "chat_id": chat_id,
                "photo": photo,
                "reply_markup": serialized,
            }
            if kwargs.get("caption"):
                payload["caption"] = str(kwargs["caption"])
            pm = _resolve_parse_mode(self, kwargs.get("parse_mode"))
            if pm:
                payload["parse_mode"] = pm
            rtid = _extract_reply_to_id(kwargs)
            if rtid:
                payload["reply_parameters"] = {
                    "message_id": rtid,
                    "allow_sending_without_reply": True,
                }
            try:
                res = await _bot_api_request(bot_token, "sendPhoto", payload)
                if isinstance(res, dict):
                    return _build_pyro_message(self, res, chat_id, reply_markup=rm)
            except (FloodWait, MessageNotModified):
                raise
            except Exception as e:
                LOGGER.warning(f"Bot API sendPhoto fallback to cbgram: {e}")
        sent = await orig_send_photo(chat_id, photo, *args, **kwargs)
        return await _apply_markup_post_send(sent, rm)

    @functools.wraps(orig_send_video)
    async def _send_video(self, chat_id, video, *args, **kwargs):
        rm = kwargs.get("reply_markup")
        sent = await orig_send_video(chat_id, video, *args, **kwargs)
        return await _apply_markup_post_send(sent, rm)

    @functools.wraps(orig_send_document)
    async def _send_document(self, chat_id, document, *args, **kwargs):
        rm = kwargs.get("reply_markup")
        sent = await orig_send_document(chat_id, document, *args, **kwargs)
        return await _apply_markup_post_send(sent, rm)

    client.send_message = types.MethodType(_send_message, client)
    client.edit_message_text = types.MethodType(_edit_message_text, client)
    client.edit_message_reply_markup = types.MethodType(_edit_reply_markup, client)
    client.send_photo = types.MethodType(_send_photo, client)
    client.send_video = types.MethodType(_send_video, client)
    client.send_document = types.MethodType(_send_document, client)
    LOGGER.info("Installed native Telegram Bot API colored button styling on cbgram client.")
