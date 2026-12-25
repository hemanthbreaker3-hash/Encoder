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

KNOWN_VIDEO_EXTS = {".mkv", ".mp4", ".avi", ".webm", ".mov", ".ts", ".m4v", ".flv"}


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


def parse_command_flags(text: Optional[str]) -> dict:
    """
    Parse command text for -en (encode), -cm (compress), -n (custom output name with extension),
    multi-quality comma lists, URLs, and legacy '| custom_name' in ANY order.

    Examples:
      /dl -en 480p
      /dl -en 480p,720p,1080p -n My Anime Ep 01.mkv
      /dl -n My Custom Movie.mp4 -cm 480p,720p
      /dl -n "Quoted Name - Part 1.mkv" -en 720p
      /ddl https://example.com/v.mp4 -en 480p,720p -n Movie Title.mkv
      /ddl https://example.com/v.mp4 | CustomName.mkv -cm 480p,720p
      /en 480p,720p -n Episode 01.mkv
      /cm 480p,720p https://example.com/v.mp4 -n Episode 01.mp4
      /af -en 720p -n Dual Audio.mkv
      /batch https://example.com/archive.zip -cm 480p,720p
    """
    raw = (text or "").strip()
    if not raw:
        return {
            "cmd": "",
            "mode": "encode",
            "qualities": [None],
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
    custom_name: Optional[str] = None

    # 1. Extract -n / --name first (supports quoted or multi-word names until next flag, URL, or '|')
    # Case A: Quoted value: -n "My Movie - Part 1.mkv" or -n 'My Movie.mp4'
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

    # Case B: Unquoted multi-word value: -n My Custom Movie.mkv (stops before -en/-cm/-n, https://, or |)
    unquoted_name_re = re.compile(
        r"(?:^|\s)(?:-n|--name)\s+(.+?)(?=\s+(?:-{1,2}(?:en|encode|cm|compress|n|name)\b|https?://)|\s*\||$)",
        re.IGNORECASE,
    )

    def _consume_unquoted_name(match):
        nonlocal custom_name
        val = (match.group(1) or "").strip()
        if val:
            custom_name = sanitize_filename(val)
        return " "

    cleaned = unquoted_name_re.sub(_consume_unquoted_name, cleaned).strip()

    # 2. Extract -en / -cm flags with optional comma-separated qualities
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

    # 3. Support legacy '| custom_filename' if -n was not explicitly given
    if "|" in cleaned:
        left, right = cleaned.split("|", 1)
        cleaned = left.strip()
        if not custom_name and right.strip():
            custom_name = sanitize_filename(right.strip())

    # 4. Extract URL and bare quality tokens (e.g. '/en 480p,720p' or '/cm https://... 480p,720p')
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
        "has_flag": has_flag,
        "url": url,
        "custom_name": custom_name or None,
    }


def format_quality_label(res: Optional[str], mode: str = "encode") -> str:
    """Human-readable badge like '480p • Encode' or '720p • Compress'."""
    if not res or res == "OG":
        q_str = "Source"
    else:
        q_str = f"{res}p"
    return f"{q_str} • Compress" if mode == "compress" else f"{q_str} • Encode"
