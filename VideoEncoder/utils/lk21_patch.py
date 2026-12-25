import re
import urllib.parse

# Patch re.sre_parse for lk21/exrex compatibility on Python 3.12+
if not hasattr(re, "sre_parse"):
    import re._parser
    re.sre_parse = re._parser


def safe_urlparse(url, *args, **kwargs):
    try:
        return urllib.parse._urlparse(url, *args, **kwargs)
    except Exception:
        return urllib.parse._urlparse("http://invalid")


# Save original function and wrap safely for lk21
if not hasattr(urllib.parse, "_urlparse"):
    urllib.parse._urlparse = urllib.parse.urlparse
    urllib.parse.urlparse = safe_urlparse

# Import lk21 AFTER monkey patch
import lk21  # noqa: F401, E402

# NOTE: pyrogram_patch is intentionally NOT imported so cbgram's native
# Rust/C save_file and download_media engine runs at full speed.
