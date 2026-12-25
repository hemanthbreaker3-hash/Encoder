import re
from typing import List, Optional, Tuple

from .encoding import get_media_streams

# Canonical (English name, Native script name) table keyed by ISO 639-1 / 639-2B / 639-2T / common aliases
_LANG_TABLE = {
    # Indian / South Asian languages
    "te": ("Telugu", "తెలుగు"),
    "tel": ("Telugu", "తెలుగు"),
    "telugu": ("Telugu", "తెలుగు"),
    "hi": ("Hindi", "हिन्दी"),
    "hin": ("Hindi", "हिन्दी"),
    "hindi": ("Hindi", "हिन्दी"),
    "ta": ("Tamil", "தமிழ்"),
    "tam": ("Tamil", "தமிழ்"),
    "tamil": ("Tamil", "தமிழ்"),
    "ml": ("Malayalam", "മലയാളം"),
    "mal": ("Malayalam", "മലയാളം"),
    "malayalam": ("Malayalam", "മലയാളം"),
    "kn": ("Kannada", "ಕನ್ನಡ"),
    "kan": ("Kannada", "ಕನ್ನಡ"),
    "kannada": ("Kannada", "ಕನ್ನಡ"),
    "bn": ("Bengali", "বাংলা"),
    "ben": ("Bengali", "বাংলা"),
    "bengali": ("Bengali", "বাংলা"),
    "bangla": ("Bengali", "বাংলা"),
    "mr": ("Marathi", "मराठी"),
    "mar": ("Marathi", "मराठी"),
    "marathi": ("Marathi", "मराठी"),
    "gu": ("Gujarati", "ગુજરાતી"),
    "guj": ("Gujarati", "ગુજરાતી"),
    "gujarati": ("Gujarati", "ગુજરાતી"),
    "pa": ("Punjabi", "ਪੰਜਾਬੀ"),
    "pan": ("Punjabi", "ਪੰਜਾਬੀ"),
    "punjabi": ("Punjabi", "ਪੰਜਾਬੀ"),
    "ur": ("Urdu", "اردو"),
    "urd": ("Urdu", "اردو"),
    "urdu": ("Urdu", "اردو"),
    "or": ("Odia", "ଓଡ଼ିଆ"),
    "ori": ("Odia", "ଓଡ଼ିଆ"),
    "odia": ("Odia", "ଓଡ଼ିଆ"),
    "oriya": ("Odia", "ଓଡ଼ିଆ"),
    "as": ("Assamese", "অসমীয়া"),
    "asm": ("Assamese", "অসমীয়া"),
    "assamese": ("Assamese", "অসমীয়া"),
    "sa": ("Sanskrit", "संस्कृतम्"),
    "san": ("Sanskrit", "संस्कृतम्"),
    "sanskrit": ("Sanskrit", "संस्कृतम्"),
    "ne": ("Nepali", "नेपाली"),
    "nep": ("Nepali", "नेपाली"),
    "nepali": ("Nepali", "नेपाली"),
    "si": ("Sinhala", "සිංහල"),
    "sin": ("Sinhala", "සිංහල"),
    "sinhala": ("Sinhala", "සිංහල"),
    "bho": ("Bhojpuri", "भोजपुरी"),
    "bhojpuri": ("Bhojpuri", "भोजपुरी"),
    # Global & Anime languages
    "en": ("English", "English"),
    "eng": ("English", "English"),
    "english": ("English", "English"),
    "ja": ("Japanese", "日本語"),
    "jpn": ("Japanese", "日本語"),
    "jap": ("Japanese", "日本語"),
    "japanese": ("Japanese", "日本語"),
    "ko": ("Korean", "한국어"),
    "kor": ("Korean", "한국어"),
    "korean": ("Korean", "한국어"),
    "zh": ("Chinese", "中文"),
    "zho": ("Chinese", "中文"),
    "chi": ("Chinese", "中文"),
    "cmn": ("Chinese", "中文"),
    "chinese": ("Chinese", "中文"),
    "mandarin": ("Chinese", "中文"),
    "yue": ("Cantonese", "粵語"),
    "cantonese": ("Cantonese", "粵語"),
    "es": ("Spanish", "Español"),
    "spa": ("Spanish", "Español"),
    "spanish": ("Spanish", "Español"),
    "fr": ("French", "Français"),
    "fra": ("French", "Français"),
    "fre": ("French", "Français"),
    "french": ("French", "Français"),
    "de": ("German", "Deutsch"),
    "deu": ("German", "Deutsch"),
    "ger": ("German", "Deutsch"),
    "german": ("German", "Deutsch"),
    "it": ("Italian", "Italiano"),
    "ita": ("Italian", "Italiano"),
    "italian": ("Italian", "Italiano"),
    "pt": ("Portuguese", "Português"),
    "por": ("Portuguese", "Português"),
    "portuguese": ("Portuguese", "Português"),
    "ru": ("Russian", "Русский"),
    "rus": ("Russian", "Русский"),
    "russian": ("Russian", "Русский"),
    "ar": ("Arabic", "العربية"),
    "ara": ("Arabic", "العربية"),
    "arabic": ("Arabic", "العربية"),
    "tr": ("Turkish", "Türkçe"),
    "tur": ("Turkish", "Türkçe"),
    "turkish": ("Turkish", "Türkçe"),
    "th": ("Thai", "ไทย"),
    "tha": ("Thai", "ไทย"),
    "thai": ("Thai", "ไทย"),
    "vi": ("Vietnamese", "Tiếng Việt"),
    "vie": ("Vietnamese", "Tiếng Việt"),
    "vietnamese": ("Vietnamese", "Tiếng Việt"),
    "id": ("Indonesian", "Bahasa Indonesia"),
    "ind": ("Indonesian", "Bahasa Indonesia"),
    "indonesian": ("Indonesian", "Bahasa Indonesia"),
    "ms": ("Malay", "Bahasa Melayu"),
    "msa": ("Malay", "Bahasa Melayu"),
    "may": ("Malay", "Bahasa Melayu"),
    "malay": ("Malay", "Bahasa Melayu"),
    "tl": ("Filipino", "Filipino"),
    "fil": ("Filipino", "Filipino"),
    "tgl": ("Filipino", "Filipino"),
    "filipino": ("Filipino", "Filipino"),
    "tagalog": ("Filipino", "Filipino"),
    "fa": ("Persian", "فارسی"),
    "fas": ("Persian", "فارسی"),
    "per": ("Persian", "فارسی"),
    "persian": ("Persian", "فارسی"),
    "pl": ("Polish", "Polski"),
    "pol": ("Polish", "Polski"),
    "polish": ("Polish", "Polski"),
    "nl": ("Dutch", "Nederlands"),
    "nld": ("Dutch", "Nederlands"),
    "dut": ("Dutch", "Nederlands"),
    "dutch": ("Dutch", "Nederlands"),
    "sv": ("Swedish", "Svenska"),
    "swe": ("Swedish", "Svenska"),
    "swedish": ("Swedish", "Svenska"),
    "uk": ("Ukrainian", "Українська"),
    "ukr": ("Ukrainian", "Українська"),
    "ukrainian": ("Ukrainian", "Українська"),
    "el": ("Greek", "Ελληνικά"),
    "ell": ("Greek", "Ελληνικά"),
    "gre": ("Greek", "Ελληνικά"),
    "greek": ("Greek", "Ελληνικά"),
    "he": ("Hebrew", "עברית"),
    "heb": ("Hebrew", "עברית"),
    "hebrew": ("Hebrew", "עברית"),
    "cs": ("Czech", "Čeština"),
    "ces": ("Czech", "Čeština"),
    "cze": ("Czech", "Čeština"),
    "czech": ("Czech", "Čeština"),
    "ro": ("Romanian", "Română"),
    "ron": ("Romanian", "Română"),
    "rum": ("Romanian", "Română"),
    "romanian": ("Romanian", "Română"),
    "hu": ("Hungarian", "Magyar"),
    "hun": ("Hungarian", "Magyar"),
    "hungarian": ("Hungarian", "Magyar"),
    "fi": ("Finnish", "Suomi"),
    "fin": ("Finnish", "Suomi"),
    "finnish": ("Finnish", "Suomi"),
    "no": ("Norwegian", "Norsk"),
    "nor": ("Norwegian", "Norsk"),
    "norwegian": ("Norwegian", "Norsk"),
    "da": ("Danish", "Dansk"),
    "dan": ("Danish", "Dansk"),
    "danish": ("Danish", "Dansk"),
}

_UNKNOWN_CODES = {"", "und", "unk", "unknown", "none", "zxx", "mul"}

# Full language names sorted longest-first for safe title keyword scanning
_TITLE_KEYWORDS = sorted(
    {k for k in _LANG_TABLE if len(k) >= 4},
    key=len,
    reverse=True,
)


def resolve_language(code_or_title: Optional[str]) -> Optional[Tuple[str, str]]:
    """Resolve an ISO language code (e.g. 'tel', 'en-US') or stream title to (English, Native)."""
    if not code_or_title:
        return None
    raw = str(code_or_title).strip().lower()
    if raw in _UNKNOWN_CODES:
        return None

    # Direct match or base subtag (e.g. 'te-in' -> 'te', 'zh-hans' -> 'zh')
    if raw in _LANG_TABLE:
        return _LANG_TABLE[raw]
    base = re.split(r"[-_]", raw)[0]
    if base in _LANG_TABLE:
        return _LANG_TABLE[base]

    # Scan title words for full language names (e.g. 'Telugu 5.1 AAC', 'Hindi Dub')
    for kw in _TITLE_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", raw):
            return _LANG_TABLE[kw]

    return None


def _lookup_lang(code_or_title: Optional[str]) -> Tuple[str, str]:
    """Always return a (English, Native) tuple for a language code/title (never None)."""
    pair = resolve_language(code_or_title)
    if pair:
        return pair
    raw = str(code_or_title or "").strip()
    if not raw or raw.lower() in _UNKNOWN_CODES:
        return "Unknown", "Unknown"
    return raw.upper(), raw.upper()


def extract_audio_languages(filepath: str) -> Tuple[str, str]:
    """
    Detect all audio stream languages in `filepath` via ffprobe.
    Returns (english_csv, native_csv), e.g.:
      ("Telugu, Hindi, English", "తెలుగు, हिन्दी, English")
    """
    streams = get_media_streams(filepath)
    en_list: List[str] = []
    native_list: List[str] = []

    for st in streams:
        if st.get("codec_type") != "audio":
            continue
        tags = st.get("tags") or {}
        # Case-insensitive lookup of language and title tags
        lang_tag = None
        title_tag = None
        for k, v in tags.items():
            kl = k.lower()
            if kl == "language":
                lang_tag = v
            elif kl == "title":
                title_tag = v

        pair = resolve_language(lang_tag) or resolve_language(title_tag)
        if pair:
            en_name, nat_name = pair
            if en_name not in en_list:
                en_list.append(en_name)
                native_list.append(nat_name)

    if not en_list:
        return "Unknown", "Unknown"
    return ", ".join(en_list), ", ".join(native_list)
