import re
from typing import List, Optional

# Map normalized quality tokens to vertical resolution strings (or "OG" for source)
QUALITY_MAP = {
    "144": "144",
    "144p": "144",
    "240": "240",
    "240p": "240",
    "360": "360",
    "360p": "360",
    "480": "480",
    "480p": "480",
    "540": "540",
    "540p": "540",
    "576": "576",
    "576p": "576",
    "720": "720",
    "720p": "720",
    "hd": "720",
    "1080": "1080",
    "1080p": "1080",
    "fhd": "1080",
    "1440": "1440",
    "1440p": "1440",
    "2k": "1440",
    "2160": "2160",
    "2160p": "2160",
    "4k": "2160",
    "og": "OG",
    "orig": "OG",
    "original": "OG",
    "source": "OG",
    "src": "OG",
}

KNOWN_VIDEO_EXTS = {".mkv", ".mp4", ".avi", ".webm", ".mov", ".ts", ".m4v", ".flv", ".3gp"}

# Lookahead stop pattern for unquoted -n values (stops before any known flag, URL, or '|')
_NEXT_FLAG_STOP = (
    r"(?=\s+(?:-{1,2}(?:en|encode|cm|compress|n|name|h\.?264|h\.?265|x264|x265|avc|hevc)(?=\s|$|\|)|https?://)|\s*\||$)"
)


def sanitize_filename(name: Optional[str]) -> str:
    """Keep spaces, brackets, dots, and hyphens while stripping unsafe OS path characters."""
    if not name:
        return ""
    clean = re.sub(r'[\\/*?:"<>|\r\n]+', "_", str(name).strip())
    clean = re.sub(r"\s+", " ", clean).strip(" .")
    return clean[:180]


def _parse_quality_list(raw: str) -> List[str]:
    """Parse comma-separated qualities like '480p,720p,1080p' -> ['480', '720', '1080']."""
    if not raw:
        return []
    result = []
    for part in raw.replace(";", ",").split(","):
        tok = part.strip().lower()
        if not tok:
            continue
        mapped = QUALITY_MAP.get(tok)
        if not mapped:
            m = re.fullmatch(r"(\d{3,4})p?", tok)
            if m:
                mapped = m.group(1)
        if mapped and mapped not in result:
            result.append(mapped)
    return result


def _is_quality_arg(token: str) -> bool:
    """Return True if token looks like a quality or comma-separated quality list."""
    if not token or token.startswith(("http://", "https://", "-")):
        return False
    parts = [p.strip().lower() for p in token.replace(";", ",").split(",") if p.strip()]
    if not parts:
        return False
    for p in parts:
        if p in QUALITY_MAP or re.fullmatch(r"\d{3,4}p?", p):
            continue
        return False
    return True


def _ends_with_video_ext(text: str) -> bool:
    low = (text or "").strip().lower()
    return any(low.endswith(ext) for ext in KNOWN_VIDEO_EXTS)


def parse_command_flags(text: Optional[str]) -> dict:
    """
    Parse command text for -en (encode), -cm (compress), -h.264 / -h.265 (codec override),
    -n (custom output name with extension), multi-quality comma lists, URLs, and legacy '| custom_name'
    in ANY order.
    """
    raw = (text or "").strip()
    if not raw:
        return {
            "cmd": "",
            "mode": "encode",
            "qualities": [None],
            "codec": None,
            "has_flag": False,
            "url": None,
            "custom_name": None,
        }

    parts = raw.split(None, 1)
    cmd = parts[0].split("@", 1)[0].lower()
    arg_str = parts[1].strip() if len(parts) > 1 else ""

    mode = "compress" if cmd in ("/cm", "/compress") else "encode"
    has_flag = cmd in ("/en", "/encode", "/cm", "/compress")
    qualities: List[str] = []
    codec: Optional[str] = None
    custom_name: Optional[str] = None

    # 1. Extract -n / --name first (supports quoted or multi-word names until next flag, URL, or '|')
    quoted_name_re = re.compile(
        r"""(?:^|\s)(?:-n|--name)\s+(?:"([^"]+)"|'([^']+)')""",
        re.IGNORECASE,
    )

    def _consume_quoted_name(match):
        nonlocal custom_name
        val = (match.group(1) or match.group(2) or "").strip()
        if val:
            custom_name = sanitize_filename(val)
        return " "

    cleaned = quoted_name_re.sub(_consume_quoted_name, arg_str)

    unquoted_name_re = re.compile(
        r"(?:^|\s)(?:-n|--name)\s+(.+?)" + _NEXT_FLAG_STOP,
        re.IGNORECASE,
    )

    def _consume_unquoted_name(match):
        nonlocal custom_name
        val = (match.group(1) or "").strip()
        leftover = []
        if val:
            # If user wrote `-n My Movie.mkv 480p,720p`, peel trailing quality tokens after the extension
            toks = val.split()
            while len(toks) > 1 and _is_quality_arg(toks[-1]):
                prefix = " ".join(toks[:-1])
                if _ends_with_video_ext(prefix) or "," in toks[-1]:
                    leftover.insert(0, toks.pop())
                else:
                    break
            final_val = " ".join(toks).strip()
            if final_val:
                custom_name = sanitize_filename(final_val)
        return f" {' '.join(leftover)} " if leftover else " "

    cleaned = unquoted_name_re.sub(_consume_unquoted_name, cleaned).strip()

    # 2. Extract -h.264 / -h.265 / -x264 / -x265 / -avc / -hevc codec flags
    codec_pattern = re.compile(
        r"(?:^|\s)(-{1,2}(?:h\.?264|h\.?265|x264|x265|avc|hevc))(?=\s|$|\|)",
        re.IGNORECASE,
    )

    def _consume_codec(match):
        nonlocal codec, has_flag
        tok = match.group(1).lower().lstrip("-").replace(".", "")
        has_flag = True
        if tok in ("h265", "x265", "hevc"):
            codec = "h265"
        else:
            codec = "h264"
        return " "

    cleaned = codec_pattern.sub(_consume_codec, cleaned).strip()

    # 3. Extract -en / -cm flags with optional comma-separated qualities
    flag_pattern = re.compile(
        r"(?:^|\s)(-{1,2}(?:en|encode|cm|compress))(?:\s+([^\s|]+(?:\s*,\s*[^\s|]+)*))?(?=\s|$|\|)",
        re.IGNORECASE,
    )

    def _consume_flag(match):
        nonlocal mode, has_flag, qualities
        flag = match.group(1).lower().lstrip("-")
        val = (match.group(2) or "").strip()
        has_flag = True
        if flag in ("cm", "compress"):
            mode = "compress"
        else:
            mode = "encode"
        if val and _is_quality_arg(val.replace(" ", "")):
            for q in _parse_quality_list(val.replace(" ", "")):
                if q not in qualities:
                    qualities.append(q)
            return " "
        return f" {val} " if val else " "

    cleaned = flag_pattern.sub(_consume_flag, cleaned).strip()

    # 4. Support legacy '| custom_filename' if -n was not explicitly given
    if "|" in cleaned:
        left, right = cleaned.split("|", 1)
        cleaned = left.strip()
        if not custom_name and right.strip():
            custom_name = sanitize_filename(right.strip())

    # 5. Extract URL and bare quality tokens
    url = None
    remaining_tokens = []
    for tok in cleaned.split():
        if not url and tok.startswith(("http://", "https://")):
            url = tok
        elif _is_quality_arg(tok):
            for q in _parse_quality_list(tok):
                if q not in qualities:
                    qualities.append(q)
        else:
            remaining_tokens.append(tok)

    if not custom_name and url and remaining_tokens:
        custom_name = sanitize_filename(" ".join(remaining_tokens)) or None

    return {
        "cmd": cmd,
        "mode": mode,
        "qualities": qualities if qualities else [None],
        "codec": codec,
        "has_flag": has_flag,
        "url": url,
        "custom_name": custom_name or None,
    }


def format_quality_label(res: Optional[str], mode: str = "encode", codec: Optional[str] = None) -> str:
    """Human-readable badge like '480p • H.265 • Compress' or '720p • Encode'."""
    q_str = "Source" if (not res or res == "OG") else f"{res}p"
    mode_str = "Lossless Copy" if mode == "copy" else ("Compress" if mode == "compress" else "Encode")
    if codec == "h265":
        return f"{q_str} • H.265 • {mode_str}"
    if codec == "h264":
        return f"{q_str} • H.264 • {mode_str}"
    return f"{q_str} • {mode_str}"
