import re
from typing import List, Optional, Tuple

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

PRESET_ALIASES = {
    "uf": "ultrafast",
    "ultrafast": "ultrafast",
    "sf": "superfast",
    "superfast": "superfast",
    "vf": "veryfast",
    "veryfast": "veryfast",
    "f": "fast",
    "ft": "fast",
    "fast": "fast",
    "m": "medium",
    "md": "medium",
    "medium": "medium",
    "s": "slow",
    "sl": "slow",
    "slow": "slow",
    "slower": "slower",
    "veryslow": "veryslow",
}

# Watermark Removal (-wr) corner/position preset aliases
WR_PRESET_ALIASES = {
    "tl": "tl",
    "topleft": "tl",
    "top-left": "tl",
    "top_left": "tl",
    "tr": "tr",
    "topright": "tr",
    "top-right": "tr",
    "top_right": "tr",
    "bl": "bl",
    "bottomleft": "bl",
    "bottom-left": "bl",
    "bottom_left": "bl",
    "br": "br",
    "bottomright": "br",
    "bottom-right": "br",
    "bottom_right": "br",
    "tc": "tc",
    "top": "tc",
    "topcenter": "tc",
    "top-center": "tc",
    "top_center": "tc",
    "bc": "bc",
    "bottom": "bc",
    "bottomcenter": "bc",
    "bottom-center": "bc",
    "bottom_center": "bc",
}

WR_SIZE_RATIOS = {
    "s": (0.12, 0.08),
    "small": (0.12, 0.08),
    "m": (0.18, 0.11),
    "medium": (0.18, 0.11),
    "l": (0.25, 0.15),
    "large": (0.25, 0.15),
}

# All recognized flag names for lookahead boundary detection (used by unquoted -n parsing)
_ALL_FLAGS_PATTERN = (
    r"en|encode|cm|compress|n|name|"
    r"h\.?264|h\.?265|x264|x265|avc|hevc|"
    r"wr|delogo|remwm|removewatermark|"
    r"af|audio|"
    r"trim|cut|"
    r"crf|preset|ext|"
    r"nowm|nometa|nosub|mute|an|doc|vid|video"
)

_NEXT_FLAG_STOP = (
    rf"(?=\s+(?:-{{1,2}}(?:{_ALL_FLAGS_PATTERN})(?=\s|=|$|\|)|https?://)|\s*\||$)"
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


def parse_timestamp_token(raw: str) -> Optional[float]:
    """
    Parse HH:MM:SS:ms, HH:MM:SS(.ms), MM:SS(.ms), or seconds
    (e.g. '90', '90s', '01:30', '00:01:20:500', '00:01:20.500', '00::01::30') into float seconds.
    Tolerates accidental double colons ('::').
    """
    s = (raw or "").strip().lower()
    if not s:
        return None
    s = re.sub(r":+", ":", s).strip(":")
    if s.endswith("s") and re.fullmatch(r"\d+(?:\.\d+)?s", s):
        s = s[:-1]
    if ":" in s:
        parts = s.split(":")
        if len(parts) not in (2, 3, 4):
            return None
        if len(parts) == 4:
            # HH:MM:SS:ms (e.g. 00:01:20:500 -> 80.500s, 00:01:20:050 -> 80.050s)
            if not re.fullmatch(r"\d+", parts[3]):
                return None
            try:
                h, m, sec = float(parts[0]), float(parts[1]), float(parts[2])
                ms_frac = float(f"0.{parts[3]}")
            except ValueError:
                return None
            if h < 0 or m < 0 or sec < 0:
                return None
            return h * 3600.0 + m * 60.0 + sec + ms_frac
        try:
            nums = [float(p) for p in parts]
        except ValueError:
            return None
        if any(n < 0 for n in nums):
            return None
        if len(nums) == 2:
            return nums[0] * 60.0 + nums[1]
        return nums[0] * 3600.0 + nums[1] * 60.0 + nums[2]
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        val = float(s)
        return val if val >= 0 else None
    return None


def _parse_single_trim_segment(seg: str) -> Optional[Tuple[float, Optional[float]]]:
    """Parse 'START-END', 'START-end', 'START_END', 'START–END', or 'START to END' into (start_s, end_s) or None."""
    s = (seg or "").strip()
    if not s or s.startswith("-") or s.startswith(("http://", "https://")):
        return None
    s = re.sub(r"[–—−]", "-", s)
    s = re.sub(r"\s+to\s+", "-", s, flags=re.IGNORECASE)
    if "_" in s and "-" not in s:
        a_u, b_u = s.split("_", 1)
        if parse_timestamp_token(a_u) is not None and (b_u.strip().lower() in ("end", "eof") or parse_timestamp_token(b_u) is not None):
            s = f"{a_u}-{b_u}"
    if "-" in s:
        a, b = s.split("-", 1)
        t_a = parse_timestamp_token(a)
        if t_a is None:
            return None
        b_clean = b.strip().lower()
        if b_clean in ("end", "eof"):
            return (t_a, None)
        t_b = parse_timestamp_token(b)
        if t_b is not None and t_b > t_a:
            return (t_a, t_b)
        return None
    return None


def parse_trim_ranges_from_str(raw: str) -> List[Tuple[float, Optional[float]]]:
    """
    Parse unlimited trim ranges from a string:
      - '00:01:00-00:02:00,00:05:00-00:06:30,00:10:00-00:12:00'
      - '00::01::00-00:02::00, 00::05::00-00::06::30'
      - '00:01:00 00:02:30'
      - '00:01:00-00:02:00 00:05:00-00:06:00'
    """
    text = (raw or "").strip()
    if not text:
        return []
    # Normalize Unicode dashes, 'to', and spaces around commas/semicolons/hyphens/newlines
    norm = re.sub(r"[–—−]", "-", text)
    norm = re.sub(r"\r?\n+", ",", norm)
    norm = re.sub(r"\s+to\s+", "-", norm, flags=re.IGNORECASE)
    norm = re.sub(r"\s*([,;])\s*", r"\1", norm)
    norm = re.sub(r"\s*-\s*", "-", norm)
    ranges: List[Tuple[float, Optional[float]]] = []
    tokens = norm.split()
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.startswith("-") or tok.startswith(("http://", "https://")):
            break
        # Comma/semicolon-separated list of ranges
        if "," in tok or ";" in tok:
            segs = [p.strip() for p in re.split(r"[,;]+", tok) if p.strip()]
            parsed_any = False
            for seg in segs:
                rng = _parse_single_trim_segment(seg)
                if rng:
                    ranges.append(rng)
                    parsed_any = True
            if parsed_any:
                i += 1
                continue
            break
        # Single 'START-END' token
        rng = _parse_single_trim_segment(tok)
        if rng:
            ranges.append(rng)
            i += 1
            continue
        # Pair of bare timestamps: 'START END'
        t1 = parse_timestamp_token(tok)
        if t1 is not None:
            if i + 1 < len(tokens):
                t2 = parse_timestamp_token(tokens[i + 1])
                if t2 is not None and t2 > t1:
                    ranges.append((t1, t2))
                    i += 2
                    continue
            ranges.append((t1, None))
            i += 1
            continue
        break
    return ranges


def _parse_single_wr_item(item: str) -> Optional[str]:
    """
    Validate a single watermark-removal region token:
      - Preset: 'tl', 'tr', 'bl', 'br', 'tc', 'bc' (optionally ':s', ':m', ':l')
      - Pixel box: 'x:y:w:h' (4 non-negative integers with w>0, h>0)
    Returns normalized string or None if invalid.
    """
    tok = (item or "").strip().lower()
    if not tok:
        return None

    # Exact pixel coordinates: x:y:w:h
    m_box = re.fullmatch(r"(\d+):(\d+):(\d+):(\d+)", tok)
    if m_box:
        x, y, w, h = (int(g) for g in m_box.groups())
        if w > 0 and h > 0:
            return f"{x}:{y}:{w}:{h}"
        return None

    # Preset with optional size suffix (e.g. 'tr:l', 'bl:s')
    if ":" in tok:
        pos_part, sz_part = tok.split(":", 1)
        norm_pos = WR_PRESET_ALIASES.get(pos_part)
        if norm_pos and sz_part in WR_SIZE_RATIOS:
            norm_sz = sz_part[0]  # s / m / l
            return f"{norm_pos}:{norm_sz}"
        return None

    norm_pos = WR_PRESET_ALIASES.get(tok)
    if norm_pos:
        return f"{norm_pos}:m"
    return None


def parse_wr_spec(raw: str) -> List[str]:
    """
    Parse a -wr region argument string into normalized region tokens.
    Supports:
      - 'tr' -> ['tr:m']
      - 'tr:l,bl:s' or 'tl+br' -> ['tr:l', 'bl:s'] / ['tl:m', 'br:m']
      - '20:15:200:60' -> ['20:15:200:60']
      - '20,15,200,60' -> ['20:15:200:60']
      - '20:15:200:60;1050:640:200:60' -> ['20:15:200:60', '1050:640:200:60']
    """
    s = (raw or "").strip().lower()
    if not s or s.startswith("-") or s.startswith(("http://", "https://")):
        return []

    # Check if the whole string is a single comma-separated 4-int box: 'x,y,w,h'
    m_csv_box = re.fullmatch(r"(\d+),(\d+),(\d+),(\d+)", s)
    if m_csv_box:
        x, y, w, h = (int(g) for g in m_csv_box.groups())
        if w > 0 and h > 0:
            return [f"{x}:{y}:{w}:{h}"]
        return []

    parts = [p.strip() for p in re.split(r"[;,+]+", s) if p.strip()]
    if not parts:
        return []
    out: List[str] = []
    for p in parts:
        norm = _parse_single_wr_item(p)
        if not norm:
            return []  # Reject non-WR tokens so '-wr 720p' doesn't swallow '720p'
        if norm not in out:
            out.append(norm)
    return out


def resolve_wr_boxes(wr_regions: List[str], width: int, height: int) -> List[Tuple[int, int, int, int]]:
    """
    Convert normalized WR region tokens (presets or 'x:y:w:h') into strictly clamped
    FFmpeg delogo pixel boxes (x, y, w, h) guaranteed inside [1..width-2, 1..height-2].
    """
    iw = max(16, int(width or 1280))
    ih = max(16, int(height or 720))
    margin_x = max(4, int(round(iw * 0.015)))
    margin_y = max(4, int(round(ih * 0.015)))

    boxes: List[Tuple[int, int, int, int]] = []
    for item in (wr_regions or []):
        tok = str(item).strip().lower()
        x = y = w = h = 0

        m_box = re.fullmatch(r"(\d+):(\d+):(\d+):(\d+)", tok)
        if m_box:
            x, y, w, h = (int(g) for g in m_box.groups())
        else:
            pos = tok
            sz = "m"
            if ":" in tok:
                pos, sz = tok.split(":", 1)
            pos = WR_PRESET_ALIASES.get(pos, "")
            if not pos:
                continue
            wr_r, hr_r = WR_SIZE_RATIOS.get(sz, WR_SIZE_RATIOS["m"])
            w = max(16, int(round(iw * wr_r)))
            h = max(16, int(round(ih * hr_r)))
            if pos == "tl":
                x, y = margin_x, margin_y
            elif pos == "tr":
                x, y = iw - w - margin_x, margin_y
            elif pos == "bl":
                x, y = margin_x, ih - h - margin_y
            elif pos == "br":
                x, y = iw - w - margin_x, ih - h - margin_y
            elif pos == "tc":
                x, y = (iw - w) // 2, margin_y
            elif pos == "bc":
                x, y = (iw - w) // 2, ih - h - margin_y
            else:
                continue

        # Strict FFmpeg delogo bounds: x>=1, y>=1, x+w <= iw-1, y+h <= ih-1
        x = max(1, min(iw - 6, int(x)))
        y = max(1, min(ih - 6, int(y)))
        w = max(4, min(iw - x - 1, int(w)))
        h = max(4, min(ih - y - 1, int(h)))
        box = (x, y, w, h)
        if box not in boxes:
            boxes.append(box)
    return boxes


def _fmt_trim_ts(sec: float) -> str:
    total_ms = max(0, int(round(float(sec) * 1000.0)))
    total_s, ms = divmod(total_ms, 1000)
    h, rem = divmod(total_s, 3600)
    m, ss = divmod(rem, 60)
    if ms:
        return f"{h:02d}:{m:02d}:{ss:02d}:{ms:03d}"
    return f"{h:02d}:{m:02d}:{ss:02d}"


def parse_command_flags(text: Optional[str]) -> dict:
    """
    Universal multi-flag command parser supporting ANY order and both '-flag val' / '-flag=val':
      - -en / --encode [480p,720p,...]
      - -cm / --compress [480p,720p,...]
      - -h.264 / -h.265 / -x264 / -x265 / -avc / -hevc
      - -wr / --delogo / --remwm [tl|tr|bl|br|tc|bc|x:y:w:h|...] (bare -wr => interactive!)
      - -af / --audio (triggers interactive Audio Track Manager in any command)
      - -trim / -cut START [END] (or START-END)
      - -crf <0-51>, -preset <uf|sf|vf|f|m|s|...>, -ext <mkv|mp4|avi>
      - -nowm, -nometa, -nosub, -mute / -an, -doc, -vid
      - -n / --name <Custom Name.mkv> (quoted or unquoted) & legacy '| Custom Name.mkv'
      - Direct URL (http:// / https://)
    """
    raw = (text or "").strip()
    if not raw:
        return {
            "cmd": "",
            "mode": "copy",
            "qualities": [None],
            "codec": None,
            "has_flag": False,
            "url": None,
            "custom_name": None,
            "af": False,
            "wr": False,
            "wr_regions": [],
            "trim": None,
            "trims": [],
            "trim_flag": False,
            "crf": None,
            "preset": None,
            "ext": None,
            "no_wm": False,
            "no_meta": False,
            "no_sub": False,
            "mute": False,
            "upload_as": None,
        }

    parts = raw.split(None, 1)
    cmd = parts[0].split("@", 1)[0].lower()
    arg_str = parts[1].strip() if len(parts) > 1 else ""

    mode = "compress" if cmd in ("/cm", "/compress") else ("encode" if cmd in ("/en", "/encode") else "copy")
    has_flag = cmd in ("/en", "/encode", "/cm", "/compress")
    qualities: List[str] = []
    codec: Optional[str] = None
    custom_name: Optional[str] = None
    af_flag = cmd == "/af"
    wr_flag = cmd in ("/wr", "/delogo", "/remwm")
    wr_regions: List[str] = []
    trim_ranges: List[Tuple[float, Optional[float]]] = []
    trim_flag = False
    crf_override: Optional[int] = None
    preset_override: Optional[str] = None
    ext_override: Optional[str] = None
    no_wm = False
    no_meta = False
    no_sub = False
    mute = False
    upload_as: Optional[str] = None

    # 1. Extract -n / --name first (quoted or unquoted up to next known flag, URL, or '|')
    quoted_name_re = re.compile(
        r"""(?:^|\s)(?:-n|--name)(?:\s+|=)(?:"([^"]+)"|'([^']+)')""",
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
        r"(?:^|\s)(?:-n|--name)(?:\s+|=)(.+?)" + _NEXT_FLAG_STOP,
        re.IGNORECASE,
    )

    def _consume_unquoted_name(match):
        nonlocal custom_name
        val = (match.group(1) or "").strip()
        leftover = []
        if val:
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

    # 2. Extract legacy '| custom_filename' if present (keep left side for flag parsing)
    if "|" in cleaned:
        left, right = cleaned.split("|", 1)
        cleaned = left.strip()
        if not custom_name and right.strip():
            custom_name = sanitize_filename(right.strip())

    # 3. Tokenize remaining args cleanly (supports '-flag=val' and '-flag val' in ANY order)
    raw_tokens = cleaned.split()
    tokens: List[str] = []
    for tok in raw_tokens:
        if tok.startswith("-") and "=" in tok and not tok.startswith(("http://", "https://")):
            k, v = tok.split("=", 1)
            tokens.append(k)
            if v:
                tokens.append(v)
        else:
            tokens.append(tok)

    url: Optional[str] = None
    remaining_tokens: List[str] = []
    i = 0
    n_toks = len(tokens)

    while i < n_toks:
        tok = tokens[i]
        low = tok.lower()

        # URLs
        if tok.startswith(("http://", "https://")):
            if not url:
                url = tok
            i += 1
            continue

        # Flags starting with - or --
        if tok.startswith("-") and len(tok) > 1:
            key = low.lstrip("-")
            key_nodot = key.replace(".", "")

            # Codec override (only takes effect when -en or -cm is explicitly used)
            if key_nodot in ("h264", "x264", "avc"):
                codec = "h264"
                i += 1
                continue
            if key_nodot in ("h265", "x265", "hevc"):
                codec = "h265"
                i += 1
                continue

            # Encode / Compress flags (consume optional following quality tokens)
            if key in ("en", "encode", "cm", "compress"):
                mode = "compress" if key in ("cm", "compress") else "encode"
                has_flag = True
                i += 1
                while i < n_toks and _is_quality_arg(tokens[i]):
                    for q in _parse_quality_list(tokens[i]):
                        if q not in qualities:
                            qualities.append(q)
                    i += 1
                continue

            # Watermark Removal (-wr / --delogo / --remwm)
            if key in ("wr", "delogo", "remwm", "removewatermark"):
                wr_flag = True
                i += 1
                while i < n_toks:
                    parsed_wr = parse_wr_spec(tokens[i])
                    if parsed_wr:
                        for r in parsed_wr:
                            if r not in wr_regions:
                                wr_regions.append(r)
                        i += 1
                    else:
                        break
                continue

            # Audio Track Manager flag (-af)
            if key in ("af", "audio"):
                af_flag = True
                i += 1
                continue

            # Trim flag (-trim / -cut): supports unlimited single or multi ranges
            # e.g. -trim 00:01:00-00:02:00,00:05:00-00:06:00, -trim 00:01:00 - 00:02:00, -trim 00:01:00 00:02:00, -trim 00:01:00-end
            if key in ("trim", "cut"):
                trim_flag = True
                i += 1
                while i < n_toks:
                    nxt = tokens[i]
                    if nxt.startswith(("http://", "https://")):
                        break
                    if nxt.startswith("-") and nxt not in ("-", "–", "—"):
                        break
                    nxt_clean = re.sub(r"[–—−]", "-", nxt).strip(",;")
                    if not nxt_clean:
                        i += 1
                        continue
                    # Comma/semicolon-separated ranges inside one token
                    if "," in nxt_clean or ";" in nxt_clean:
                        segs = [p.strip() for p in re.split(r"[,;]+", nxt_clean) if p.strip()]
                        parsed_segs = []
                        all_ok = True
                        for seg in segs:
                            rng = _parse_single_trim_segment(seg)
                            if rng:
                                parsed_segs.append(rng)
                            else:
                                all_ok = False
                                break
                        if all_ok and parsed_segs:
                            trim_ranges.extend(parsed_segs)
                            i += 1
                            continue
                        break
                    # Single 'START-END' or 'START-end' token
                    rng = _parse_single_trim_segment(nxt_clean)
                    if rng:
                        trim_ranges.append(rng)
                        i += 1
                        continue
                    # Bare timestamp 'START' optionally followed by '-' / 'to' / 'END' / 'end'
                    t1 = parse_timestamp_token(nxt_clean)
                    if t1 is not None:
                        i += 1
                        t2 = None
                        if i < n_toks:
                            sep_tok = re.sub(r"[–—−]", "-", tokens[i]).strip(",;")
                            if sep_tok.lower() in ("-", "to") and (i + 1) < n_toks:
                                end_tok = tokens[i + 1].strip(",;")
                                if end_tok.lower() in ("end", "eof"):
                                    t2 = None
                                    i += 2
                                else:
                                    cand_t2 = parse_timestamp_token(end_tok)
                                    if cand_t2 is not None and cand_t2 > t1:
                                        t2 = cand_t2
                                        i += 2
                            elif not sep_tok.startswith("-") and "-" not in sep_tok and "," not in sep_tok:
                                if sep_tok.lower() in ("end", "eof"):
                                    t2 = None
                                    i += 1
                                else:
                                    cand_t2 = parse_timestamp_token(sep_tok)
                                    if cand_t2 is not None and cand_t2 > t1:
                                        t2 = cand_t2
                                        i += 1
                        trim_ranges.append((t1, t2))
                        continue
                    break
                continue

            # CRF override (-crf 24)
            if key == "crf":
                i += 1
                if i < n_toks and tokens[i].isdigit():
                    crf_override = max(0, min(51, int(tokens[i])))
                    i += 1
                continue

            # Preset override (-preset fast / -preset sf)
            if key == "preset":
                i += 1
                if i < n_toks and tokens[i].lower() in PRESET_ALIASES:
                    preset_override = PRESET_ALIASES[tokens[i].lower()]
                    i += 1
                continue

            # Container override (-ext mp4 / -ext mkv)
            if key == "ext":
                i += 1
                if i < n_toks and tokens[i].lower().lstrip(".") in ("mkv", "mp4", "avi"):
                    ext_override = tokens[i].lower().lstrip(".").upper()
                    i += 1
                continue

            # Boolean modifiers
            if key == "nowm":
                no_wm = True
                i += 1
                continue
            if key == "nometa":
                no_meta = True
                i += 1
                continue
            if key == "nosub":
                no_sub = True
                i += 1
                continue
            if key in ("mute", "an"):
                mute = True
                i += 1
                continue
            if key == "doc":
                upload_as = "doc"
                i += 1
                continue
            if key in ("vid", "video"):
                upload_as = "video"
                i += 1
                continue

        # Bare region tokens immediately valid when command is /wr (e.g., '/wr tr', '/wr 10:10:200:60')
        if cmd in ("/wr", "/delogo", "/remwm") and not wr_regions:
            bare_wr = parse_wr_spec(tok)
            if bare_wr:
                for r in bare_wr:
                    if r not in wr_regions:
                        wr_regions.append(r)
                i += 1
                continue

        # Bare quality tokens (e.g., '/en 480p,720p')
        if _is_quality_arg(tok):
            for q in _parse_quality_list(tok):
                if q not in qualities:
                    qualities.append(q)
            i += 1
            continue

        remaining_tokens.append(tok)
        i += 1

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
        "af": af_flag,
        "wr": wr_flag,
        "wr_regions": wr_regions,
        "trim": trim_ranges[0] if trim_ranges else None,
        "trims": trim_ranges,
        "trim_flag": trim_flag,
        "crf": crf_override,
        "preset": preset_override,
        "ext": ext_override,
        "no_wm": no_wm,
        "no_meta": no_meta,
        "no_sub": no_sub,
        "mute": mute,
        "upload_as": upload_as,
    }


def effective_task_mode(parsed: dict) -> str:
    """
    Strictly lossless copy by default.
    Encodes/compresses ONLY when the user explicitly uses -en/--encode (/en, /encode)
    or -cm/--compress (/cm, /compress) — or -wr (delogo), which physically requires a video pass.
    Codec/CRF/preset/quality flags alone without -en or -cm stay lossless copy.
    """
    if parsed.get("has_flag"):
        m = parsed.get("mode")
        return m if m in ("encode", "compress") else "encode"
    if parsed.get("wr"):
        return "encode"
    return "copy"


def build_task_opts(parsed: dict, wr_regions_override: Optional[List[str]] = None) -> dict:
    """Pack per-task pipeline flags into a clean dict for handle_encode() / encode()."""
    regions = wr_regions_override if wr_regions_override is not None else list(parsed.get("wr_regions") or [])
    return {
        "wr_regions": regions,
        "trim": parsed.get("trim"),
        "trims": list(parsed.get("trims") or ([] if not parsed.get("trim") else [parsed["trim"]])),
        "crf": parsed.get("crf"),
        "preset": parsed.get("preset"),
        "ext": parsed.get("ext"),
        "no_wm": bool(parsed.get("no_wm")),
        "no_meta": bool(parsed.get("no_meta")),
        "no_sub": bool(parsed.get("no_sub")),
        "mute": bool(parsed.get("mute")),
        "upload_as": parsed.get("upload_as"),
        "wr_only_source": bool(parsed.get("wr") and not parsed.get("has_flag")),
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


def format_pipeline_summary(parsed: dict, wr_regions: Optional[List[str]] = None) -> str:
    """Compact summary of active pipeline flags for status cards."""
    badges = []
    regions = wr_regions if wr_regions is not None else (parsed.get("wr_regions") or [])
    if parsed.get("wr") or regions:
        if regions:
            badges.append(f"WR({','.join(r.upper() for r in regions[:2])})")
        else:
            badges.append("WR(Interactive)")
    if parsed.get("af"):
        badges.append("AF")
    trims_list = parsed.get("trims") or ([] if not parsed.get("trim") else [parsed["trim"]])
    if len(trims_list) > 1:
        badges.append(f"Trim({len(trims_list)} Clips)")
    elif len(trims_list) == 1:
        t1, t2 = trims_list[0]
        badges.append(f"Trim({_fmt_trim_ts(t1)}-{_fmt_trim_ts(t2) if t2 is not None else 'End'})")
    if parsed.get("crf") is not None:
        badges.append(f"CRF {parsed['crf']}")
    if parsed.get("preset"):
        badges.append(parsed["preset"])
    if parsed.get("no_wm"):
        badges.append("NoWM")
    if parsed.get("no_sub"):
        badges.append("NoSub")
    if parsed.get("mute"):
        badges.append("Mute")
    if parsed.get("upload_as"):
        badges.append("Doc" if parsed["upload_as"] == "doc" else "Video")
    return " • ".join(badges)
