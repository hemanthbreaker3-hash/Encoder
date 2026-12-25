import warnings
warnings.filterwarnings("ignore", message="pkg_resources is deprecated", category=UserWarning)
import re
import sys
import types
import urllib.parse

# Patch re.sre_parse for lk21/exrex compatibility on Python 3.12+
if not hasattr(re, "sre_parse"):
    import re._parser
    re.sre_parse = re._parser

# Shim pkg_resources if removed by setuptools>=82 (required by lk21.cli)
try:
    import pkg_resources  # noqa: F401
except ModuleNotFoundError:
    _pkg_mod = types.ModuleType("pkg_resources")
    try:
        from packaging.version import parse as _parse_version
    except Exception:
        def _parse_version(v):
            return tuple(int(x) if x.isdigit() else x for x in re.split(r"[.\-+]", str(v)))
    _pkg_mod.parse_version = _parse_version
    sys.modules["pkg_resources"] = _pkg_mod


def safe_urlparse(url, *args, **kwargs):
    try:
        return urllib.parse._urlparse(url, *args, **kwargs)
    except Exception:
        return urllib.parse._urlparse("http://invalid")


# Save original function and wrap safely for lk21
if not hasattr(urllib.parse, "_urlparse"):
    urllib.parse._urlparse = urllib.parse.urlparse
    urllib.parse.urlparse = safe_urlparse

# Import lk21 AFTER monkey patches
try:
    import lk21  # noqa: F401, E402
except Exception:
    pass

# NOTE: pyrogram_patch is intentionally NOT imported so cbgram's native
# Rust/C save_file and download_media engine runs at full speed.
