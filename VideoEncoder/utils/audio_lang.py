import asyncio
import json
import re
import subprocess
from typing import List, Optional

_LANG_ALIASES = {
    "te": "tel", "tel": "tel", "telugu": "tel",
    "hi": "hin", "hin": "hin", "hindi": "hin",
    "ta": "tam", "tam": "tam", "tamil": "tam",
    "en": "eng", "eng": "eng", "english": "eng",
    "ja": "jpn", "jp": "jpn", "jpn": "jpn", "japanese": "jpn",
    "ml": "mal", "mal": "mal", "malayalam": "mal",
    "kn": "kan", "kan": "kan", "kannada": "kan",
    "ko": "kor", "kr": "kor", "kor": "kor", "korean": "kor",
    "bn": "ben", "ben": "ben", "bengali": "ben",
    "mr": "mar", "mar": "mar", "marathi": "mar",
    "gu": "guj", "guj": "guj", "gujarati": "guj",
    "pa": "pan", "pan": "pan", "punjabi": "pan",
    "ur": "urd", "urd": "urd", "urdu": "urd",
    "fr": "fre", "fre": "fre", "fra": "fre", "french": "fre",
    "es": "spa", "spa": "spa", "spanish": "spa",
    "de": "ger", "ger": "ger", "deu": "ger", "german": "ger",
    "it": "ita", "ita": "ita", "italian": "ita",
    "ru": "rus", "rus": "rus", "russian": "rus",
    "zh": "chi", "chi": "chi", "zho": "chi", "chinese": "chi",
    "ar": "ara", "ara": "ara", "arabic": "ara",
    "pt": "por", "por": "por", "portuguese": "por",
    "tr": "tur", "tur": "tur", "turkish": "tur",
    "th": "tha", "tha": "tha", "thai": "tha",
    "id": "ind", "ind": "ind", "indonesian": "ind",
}

_LANG_DISPLAY = {
    "tel": "🇮🇳 Telugu (tel)",
    "hin": "🇮🇳 Hindi (hin)",
    "tam": "🇮🇳 Tamil (tam)",
    "eng": "🇬🇧 English (eng)",
    "jpn": "🇯🇵 Japanese (jpn)",
    "mal": "🇮🇳 Malayalam (mal)",
    "kan": "🇮🇳 Kannada (kan)",
    "kor": "🇰🇷 Korean (kor)",
    "ben": "🇮🇳 Bengali (ben)",
    "mar": "🇮🇳 Marathi (mar)",
    "guj": "🇮🇳 Gujarati (guj)",
    "pan": "🇮🇳 Punjabi (pan)",
    "urd": "🇵🇰 Urdu (urd)",
    "fre": "🇫🇷 French (fre)",
    "spa": "🇪🇸 Spanish (spa)",
    "ger": "🇩🇪 German (ger)",
    "ita": "🇮🇹 Italian (ita)",
    "rus": "🇷🇺 Russian (rus)",
    "chi": "🇨🇳 Chinese (chi)",
    "ara": "🇸🇦 Arabic (ara)",
}

_UNTAGGED_VALUES = frozenset(("", "und", "unk", "unknown", "none", "null", "n/a"))


def normalize_iso_lang(raw: Optional[str]) -> Optional[str]:
    """Normalize a language name, 2-letter, or 3-letter ISO code into a clean 3-letter lowercase ISO-639-2 code."""
    if not raw:
        return None
    s = re.sub(r"[^a-zA-Z]", "", str(raw).strip()).lower()
    if not s or s in ("off", "none", "disable", "disabled", "clear", "unset", "und"):
        return None
    if s in _LANG_ALIASES:
        return _LANG_ALIASES[s]
    if len(s) == 3:
        return s
    return None


def format_lang_label(code: Optional[str]) -> str:
    if not code:
        return "Off (Keep Original)"
    c = str(code).strip().lower()
    return _LANG_DISPLAY.get(c, f"🌐 {c.upper()} ({c})")


def is_untagged_lang(lang: Optional[str]) -> bool:
    if not lang:
        return True
    return str(lang).strip().lower() in _UNTAGGED_VALUES


def probe_audio_langs(filepath: str) -> List[str]:
    """Return a list of lowercase language tags (or '' if missing) for every audio stream in filepath."""
    if not filepath:
        return []
    try:
        out = subprocess.check_output(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "a",
                "-show_entries", "stream_tags=language",
                "-of", "json",
                filepath,
            ],
            stderr=subprocess.DEVNULL,
            timeout=25,
        )
        data = json.loads(out.decode("utf-8", errors="replace"))
        streams = data.get("streams") or []
        res = []
        for st in streams:
            tags = st.get("tags") or {}
            lang = tags.get("language") or tags.get("LANGUAGE") or ""
            res.append(str(lang).strip().lower())
        return res
    except Exception:
        return []


async def probe_audio_langs_async(filepath: str) -> List[str]:
    return await asyncio.to_thread(probe_audio_langs, filepath)


def build_default_audio_lang_args(
    filepath: str,
    default_lang: Optional[str],
    audio_map: Optional[list] = None,
    probed_langs: Optional[List[str]] = None,
) -> List[str]:
    """
    Build FFmpeg `-metadata:s:a:N language=<default_lang>` flags ONLY for audio tracks that
    do not already have a real language tag (missing, empty, or 'und').
    Preserves all existing real language tags untouched.
    """
    lang_code = normalize_iso_lang(default_lang)
    if not lang_code:
        return []

    langs = probed_langs if probed_langs is not None else probe_audio_langs(filepath)
    args: List[str] = []

    if audio_map:
        for out_idx, entry in enumerate(audio_map):
            if isinstance(entry, dict):
                override_lang = entry.get("lang")
                if override_lang and not is_untagged_lang(override_lang):
                    continue
                src_idx = entry.get("idx")
                if isinstance(src_idx, int) and 0 <= src_idx < len(langs):
                    if not is_untagged_lang(langs[src_idx]):
                        continue
            elif isinstance(entry, int):
                if 0 <= entry < len(langs) and not is_untagged_lang(langs[entry]):
                    continue
            args.extend([f"-metadata:s:a:{out_idx}", f"language={lang_code}"])
        return args

    for idx, tag in enumerate(langs):
        if is_untagged_lang(tag):
            args.extend([f"-metadata:s:a:{idx}", f"language={lang_code}"])
    return args
