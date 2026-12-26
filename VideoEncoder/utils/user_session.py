import asyncio
import os
import re

from pyrogram import Client, enums

from .. import LOGGER, api_hash, api_id, max_concurrent, workers_count
from .database.access_db import db

_lock = asyncio.Lock()
_user_client = None
_session_meta = {
    "active": False,
    "id": None,
    "name": None,
    "username": None,
    "is_premium": False,
    "max_gb": 2,
    "error": None,
}

# Telegram bot upload ceiling is 2000 MiB (2,097,152,000 bytes); route anything >= 1990 MiB via User Session
TWO_GB_LIMIT_BYTES = 1990 * 1024 * 1024


def _reset_meta(error=None):
    _session_meta.update(
        {
            "active": False,
            "id": None,
            "name": None,
            "username": None,
            "is_premium": False,
            "max_gb": 2,
            "error": error,
        }
    )


async def stop_user_session():
    global _user_client
    async with _lock:
        if _user_client is not None:
            try:
                await _user_client.stop()
            except Exception as e:
                LOGGER.warning(f"Error stopping user session client: {e}")
            _user_client = None
        _reset_meta()


async def start_user_session(session_str: str) -> dict:
    """Validate and start a max-speed cbgram User Session client for >2GB uploads."""
    global _user_client
    s = re.sub(r"[\s`\"\']+", "", str(session_str or ""))
    if not s:
        await stop_user_session()
        raise ValueError("Session string cannot be empty.")

    async with _lock:
        if _user_client is not None:
            try:
                await _user_client.stop()
            except Exception:
                pass
            _user_client = None
            _reset_meta()

        # Max Full-Speed cbgram + cbcrypto tuning strictly for User Session client
        user_max_concurrent = max(24, int(os.getenv("USER_MAX_CONCURRENT_TRANSMISSIONS", "32")), int(max_concurrent or 1))
        user_workers = max(24, int(os.getenv("USER_WORKERS", "32")), int(workers_count or 1))
        client = Client(
            "ALONEKINGSTAR_USER_UPLOADER",
            in_memory=True,
            session_string=s,
            api_id=api_id,
            api_hash=api_hash,
            parse_mode=enums.ParseMode.HTML,
            sleep_threshold=60,
            max_concurrent_transmissions=user_max_concurrent,
            workers=user_workers,
            ipv6=False,
            no_updates=True,
        )
        try:
            await client.start()
            me = await client.get_me()
            if getattr(me, "is_bot", False):
                await client.stop()
                raise ValueError("Bot session string detected. Please provide a USER account session string (Pyrogram/cbgram v2).")

            is_prem = bool(getattr(me, "is_premium", False))
            full_name = " ".join(x for x in (getattr(me, "first_name", ""), getattr(me, "last_name", "")) if x).strip() or str(me.id)
            _user_client = client
            _session_meta.update(
                {
                    "active": True,
                    "id": me.id,
                    "name": full_name,
                    "username": getattr(me, "username", None),
                    "is_premium": is_prem,
                    "max_gb": 4 if is_prem else 2,
                    "error": None,
                }
            )
            LOGGER.info(
                f"User Session Uploader active: {full_name} (@{me.username or 'no_username'}) | "
                f"Premium={is_prem} | MaxUpload={_session_meta['max_gb']}GB | cbgram MAX_SPEED concurrent={user_max_concurrent} workers={user_workers}"
            )
            return dict(_session_meta)
        except Exception as e:
            try:
                await client.stop()
            except Exception:
                pass
            _reset_meta(error=str(e))
            raise


async def init_user_session_from_db():
    """Initialize User Session at startup from MongoDB (or optional SESSION_STRING env)."""
    saved = None
    try:
        saved = await db.get_session_string()
    except Exception as e:
        LOGGER.warning(f"Could not read session_string from MongoDB: {e}")

    if not saved:
        saved = (os.getenv("SESSION_STRING") or os.getenv("STRING_SESSION") or "").strip() or None

    if not saved:
        return None

    try:
        return await start_user_session(saved)
    except Exception as e:
        LOGGER.warning(f"Saved User Session failed to start at boot: {e}")
        return None


async def get_user_client():
    """Return active cbgram User Session Client, lazily starting from DB if needed."""
    global _user_client
    if _user_client is not None and _session_meta.get("active"):
        return _user_client
    saved = None
    try:
        saved = await db.get_session_string()
    except Exception:
        saved = None
    if not saved:
        saved = (os.getenv("SESSION_STRING") or os.getenv("STRING_SESSION") or "").strip() or None
    if not saved:
        return None
    try:
        await start_user_session(saved)
        return _user_client
    except Exception as e:
        LOGGER.error(f"Could not start User Session client: {e}")
        return None


async def get_session_info() -> dict:
    info = dict(_session_meta)
    try:
        saved = await db.get_session_string()
    except Exception:
        saved = None
    info["has_saved"] = bool(saved or os.getenv("SESSION_STRING") or os.getenv("STRING_SESSION"))
    return info
