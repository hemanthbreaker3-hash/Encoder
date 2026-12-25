import inspect
import re
from typing import Optional

from pyrogram.types import InlineKeyboardButton

_SC_MAP = str.maketrans(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ",
)

# Preserve HTML tags, entities, URLs, @handles, {placeholders}, and /commands verbatim
_SKIP_RE = re.compile(
    r"(<[^>]+>|&[a-zA-Z0-9#]+;|https?://\S+|@[A-Za-z0-9_]+|\{[a-zA-Z0-9_]+\}|(?<!\w)/[a-zA-Z0-9_]+)"
)

# Cache detected native Telegram KeyboardButtonStyle adapter for the active pyrogram/cbgram build
_STYLE_ADAPTER = None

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


def _infer_style(text: str, callback_data: Optional[str] = None, url: Optional[str] = None) -> str:
    """
    Assign native Telegram KeyboardButtonStyle semantic color:
      - 'danger'  (red)   -> destructive / stop / close / off actions
      - 'success' (green) -> positive / add / confirm / refresh / on actions
      - 'primary' (blue)  -> main navigation / settings / info / links
    """
    raw_t = (text or "").strip()
    low_t = raw_t.lower()
    low_cb = (callback_data or "").lower()
    combined = f"{low_t} {low_cb}"

    # Explicit ON/OFF toggle detection first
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


def _make_raw_style(style_name: str):
    """Build MTProto raw.types.KeyboardButtonStyle(bg_primary/bg_danger/bg_success)."""
    try:
        from pyrogram import raw

        cls = getattr(raw.types, "KeyboardButtonStyle", None)
        if cls is None:
            return None
        if style_name == "primary":
            return cls(bg_primary=True)
        if style_name == "danger":
            return cls(bg_danger=True)
        if style_name == "success":
            return cls(bg_success=True)
    except Exception:
        pass
    return None


def _detect_style_adapter():
    """
    Probe the installed pyrogram/cbgram build once and return a callable
    `(text, kwargs, style_name) -> InlineKeyboardButton` that attaches Telegram's
    native KeyboardButtonStyle (https://core.telegram.org/api/bots/buttons).
    """
    global _STYLE_ADAPTER
    if _STYLE_ADAPTER is not None:
        return _STYLE_ADAPTER

    try:
        sig = inspect.signature(InlineKeyboardButton.__init__)
        accepts_style = "style" in sig.parameters
    except Exception:
        accepts_style = False

    def _try_candidate(build_style_val):
        try:
            val = build_style_val("primary")
            if val is None:
                return None
            probe = InlineKeyboardButton("test", callback_data="test", style=val)
            # Verify MTProto serialization succeeds when write() is available
            if hasattr(probe, "write"):
                probe.write()
            return build_style_val
        except Exception:
            return None

    if accepts_style:
        # 1. pyrogram.enums.ButtonStyle (PRIMARY / DANGER / SUCCESS)
        def _from_enum(name: str):
            from pyrogram import enums

            bs = getattr(enums, "ButtonStyle", None)
            if bs is None:
                return None
            return getattr(bs, name.upper(), None)

        # 2. pyrogram.types.KeyboardButtonStyle(bg_primary=True, ...)
        def _from_types_kbs(name: str):
            from pyrogram import types as ptypes

            kbs = getattr(ptypes, "KeyboardButtonStyle", None)
            if kbs is None:
                return None
            return kbs(**{f"bg_{name}": True})

        # 3. pyrogram.raw.types.KeyboardButtonStyle(bg_primary=True, ...)
        def _from_raw_kbs(name: str):
            return _make_raw_style(name)

        # 4. Plain string ('primary' / 'danger' / 'success')
        def _from_str(name: str):
            return name

        for builder in (_from_enum, _from_types_kbs, _from_raw_kbs, _from_str):
            winner = _try_candidate(builder)
            if winner is not None:
                def _adapter_native(text, kwargs, style_name, _w=winner):
                    sv = _w(style_name) if style_name in ("primary", "danger", "success") else None
                    if sv is not None:
                        return InlineKeyboardButton(text, style=sv, **kwargs)
                    return InlineKeyboardButton(text, **kwargs)

                _STYLE_ADAPTER = _adapter_native
                return _STYLE_ADAPTER

    # 5. Direct MTProto raw.types.KeyboardButtonStyle injection on button.write()
    if _make_raw_style("primary") is not None:
        def _adapter_raw_patch(text, kwargs, style_name):
            button = InlineKeyboardButton(text, **kwargs)
            if style_name in ("primary", "danger", "success") and hasattr(button, "write"):
                orig_write = button.write

                def _styled_write(_orig=orig_write, _sn=style_name):
                    raw_btn = _orig()
                    rs = _make_raw_style(_sn)
                    if rs is not None and hasattr(raw_btn, "style"):
                        raw_btn.style = rs
                    return raw_btn

                button.write = _styled_write
            return button

        _STYLE_ADAPTER = _adapter_raw_patch
        return _STYLE_ADAPTER

    # 6. Safe fallback if running on an older TL layer without KeyboardButtonStyle
    def _adapter_plain(text, kwargs, _style_name):
        return InlineKeyboardButton(text, **kwargs)

    _STYLE_ADAPTER = _adapter_plain
    return _STYLE_ADAPTER


def btn(
    text: str,
    callback_data: Optional[str] = None,
    url: Optional[str] = None,
    style: Optional[str] = None,
) -> InlineKeyboardButton:
    """
    Create a native Telegram colored InlineKeyboardButton with crisp tiny small-caps text.
    `style` can be 'primary' (blue), 'success' (green), 'danger' (red), 'default' (neutral),
    or omitted for automatic semantic coloring.
    """
    styled_text = sc(text)
    chosen_style = (style or _infer_style(text, callback_data=callback_data, url=url)).lower()
    kwargs = {"url": url} if url is not None else {"callback_data": callback_data}
    adapter = _detect_style_adapter()
    return adapter(styled_text, kwargs, chosen_style)
