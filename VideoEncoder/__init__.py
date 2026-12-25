import asyncio
import logging
import os
import sys
import time
from io import BytesIO, StringIO
from logging.handlers import RotatingFileHandler
from os import getenv

from dotenv import load_dotenv

# Enable uvloop for cbgram when available and requested
if (getenv("CBGRAM_UVLOOP", "1") or "1").lower() in ("1", "true", "yes"):
    try:
        import uvloop
        uvloop.install()
    except Exception:
        pass

# Ensure a current event loop exists before instantiating cbgram Client / Motor
try:
    asyncio.get_event_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

from pyrogram import Client, enums  # Provided by cbgram

botStartTime = time.time()

# Strict env priority: shell/Docker env > .env > config.env > defaults
if os.path.exists(".env"):
    load_dotenv(".env", override=False)
if os.path.exists("config.env"):
    load_dotenv("config.env", override=False)

# Branding Constants
BOT_NAME = "ALONEKINGSTAR"
BOT_HANDLE = "@ALONEKINGSTARBACKAGAIN"
BOT_URL = "https://t.me/ALONEKINGSTARBACKAGAIN"


def _clean_env(name: str, default: str = "") -> str:
    val = (getenv(name) or default).strip()
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        val = val[1:-1].strip()
    return val


def _parse_int_list(env_name: str) -> list:
    raw = _clean_env(env_name)
    result = []
    for item in raw.replace(",", " ").split():
        try:
            result.append(int(item))
        except ValueError:
            pass
    return list(set(result))


# Main Required Credentials: API_ID, API_HASH, BOT_TOKEN, OWNER_ID, DATABASE_URL (or MONGO_URI)
_api_id_raw = _clean_env("API_ID")
try:
    api_id = int(_api_id_raw)
except ValueError:
    logging.error("API_ID is missing or invalid. Export API_ID or set it in .env / config.env.")
    sys.exit(1)

api_hash = _clean_env("API_HASH")
bot_token = _clean_env("BOT_TOKEN")
owner = _parse_int_list("OWNER_ID")
database = _clean_env("DATABASE_URL") or _clean_env("MONGO_URI")

if not api_hash or not bot_token or not owner or not database:
    logging.error(
        "Required credentials missing: API_ID, API_HASH, BOT_TOKEN, OWNER_ID, and DATABASE_URL (or MONGO_URI) must be set."
    )
    sys.exit(1)

# Optional Credentials & Defaults
session = _clean_env("SESSION_NAME") or "ALONEKINGSTAR"

drive_dir = _clean_env("DRIVE_DIR") or None
index = _clean_env("INDEX_URL").rstrip("/") or None

download_dir = _clean_env("DOWNLOAD_DIR") or "downloads/"
encode_dir = _clean_env("ENCODE_DIR") or "encodes/"
if not download_dir.endswith(os.sep):
    download_dir = download_dir + os.sep
if not encode_dir.endswith(os.sep):
    encode_dir = encode_dir + os.sep

sudo_users = _parse_int_list("SUDO_USERS")
everyone = _parse_int_list("EVERYONE_CHATS")
all = everyone + sudo_users + owner

# LOG_CHANNEL is completely optional (can also be managed anytime via /panel)
_log_raw = _clean_env("LOG_CHANNEL")
try:
    log = int(_log_raw) if _log_raw else None
except ValueError:
    log = None

# Web Health Server Port & cbgram Concurrency
try:
    port = int(_clean_env("PORT", "8080"))
except ValueError:
    port = 8080

try:
    max_concurrent = int(_clean_env("CBGRAM_MAX_CONCURRENT", "16"))
except ValueError:
    max_concurrent = 16

try:
    workers_count = int(_clean_env("CBGRAM_WORKERS", "32"))
except ValueError:
    workers_count = 32

data = []

PROGRESS = """
<b>• Processed:</b> <code>{0}</code> / <code>{1}</code>
<b>• Speed:</b> <code>{2}</code>
<b>• ETA:</b> <code>{3}</code>
"""

video_mimetype = [
    "video/x-flv",
    "video/mp4",
    "application/x-mpegURL",
    "video/MP2T",
    "video/3gpp",
    "video/quicktime",
    "video/x-msvideo",
    "video/x-ms-wmv",
    "video/x-matroska",
    "video/webm",
    "video/x-m4v",
    "video/mpeg",
]


def memory_file(name=None, contents=None, *, bytes=True):
    if isinstance(contents, str) and bytes:
        contents = contents.encode()
    file = BytesIO() if bytes else StringIO()
    if name:
        file.name = name
    if contents:
        file.write(contents)
        file.seek(0)
    return file


# Ensure Required Directories Exist
os.makedirs(download_dir, exist_ok=True)
os.makedirs(encode_dir, exist_ok=True)
os.makedirs("VideoEncoder/utils/extras", exist_ok=True)

# Logging Setup
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    datefmt="%d-%b-%y %H:%M:%S",
    handlers=[
        RotatingFileHandler(
            "VideoEncoder/utils/extras/logs.txt",
            maxBytes=10 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        ),
        logging.StreamHandler(),
    ],
)

logging.getLogger("pyrogram").setLevel(logging.WARNING)
logging.getLogger("urllib3").setLevel(logging.WARNING)
logging.getLogger("pymongo").setLevel(logging.WARNING)
LOGGER = logging.getLogger(__name__)

# Ensure one canonical asyncio event loop exists BEFORE instantiating cbgram Client
import asyncio as _asyncio

try:
    BOT_LOOP = _asyncio.get_event_loop()
    if BOT_LOOP.is_closed():
        raise RuntimeError("closed")
except RuntimeError:
    BOT_LOOP = _asyncio.new_event_loop()
    _asyncio.set_event_loop(BOT_LOOP)

# cbgram Client (plugins are explicitly imported in __main__.py via @app decorators)
app = Client(
    session,
    in_memory=True,
    bot_token=bot_token,
    api_id=api_id,
    api_hash=api_hash,
    parse_mode=enums.ParseMode.HTML,
    sleep_threshold=30,
    max_concurrent_transmissions=max_concurrent,
    workers=workers_count,
    ipv6=False,
)

from .utils.ui_style import install_bot_api_colored_buttons

install_bot_api_colored_buttons(app, bot_token)
